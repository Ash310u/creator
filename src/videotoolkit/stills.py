"""Slow pan-and-zoom clips from still images, for photos used as B-roll.

Each frame is resampled with sub-pixel precision (OpenCV), so slow moves don't
judder the way FFmpeg's zoompan does. The move eases in and out and is aimed at
the largest face, or the centre. Clips are cached by image, move and size.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from . import faces
from .project import Project, ProjectError

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
MOVES = ["auto", "none", "zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down"]


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


def focus_point(img: np.ndarray, focus: str) -> tuple[float, float]:
    """Point to aim the move at, as fractions of the image: the largest face, or the centre."""
    if focus == "center":
        return 0.5, 0.5
    h, w = img.shape[:2]
    small_w = min(960, w)
    small = cv2.resize(img, (small_w, max(1, round(small_w * h / w))))
    found = faces.detect_in_frame(small)
    if not found:
        return 0.5, 0.45
    x, y, fw, fh, _ = max(found, key=lambda f: f[2] * f[3])
    return (x + fw / 2) / small_w, (y + fh / 2) / small.shape[0]


def resolve_move(move: str, key: str) -> str:
    """'auto' alternates between zooming in and out, chosen by the file name, so neighbours differ."""
    if move != "auto":
        return move
    return "zoom_in" if int(hashlib.md5(key.encode()).hexdigest(), 16) % 2 == 0 else "zoom_out"


def plan_move(move: str, amount: float) -> tuple[float, float, float, float]:
    """(start zoom, end zoom, drift x, drift y); drift is a fraction of the image size."""
    a = amount
    return {
        "none": (1.0, 1.0, 0.0, 0.0),
        "zoom_in": (1.0, 1.0 + a, 0.0, 0.0),
        "zoom_out": (1.0 + a, 1.0, 0.0, 0.0),
        "pan_left": (1.0 + a, 1.0 + a, -a / 2, 0.0),
        "pan_right": (1.0 + a, 1.0 + a, a / 2, 0.0),
        "pan_up": (1.0 + a, 1.0 + a, 0.0, -a / 2),
        "pan_down": (1.0 + a, 1.0 + a, 0.0, a / 2),
    }[move]


def make_clip(project: Project, image: str, size: tuple[int, int], duration: float, fps: float,
              move: str = "auto", amount: float = 0.15, focus: str = "face",
              focus_xy: tuple[float, float] | None = None) -> Path:
    """Render (or reuse) a pan-and-zoom clip of `image` at `size` for `duration` seconds."""
    src = Path(image)
    stat = src.stat()
    move = resolve_move(move, src.name)
    settings: dict[str, Any] = {"img": str(src), "m": stat.st_mtime_ns, "s": stat.st_size, "size": size,
                                "d": round(duration, 3), "fps": round(fps, 3), "move": move, "a": amount,
                                "f": focus, "xy": focus_xy, "v": 1}
    key = hashlib.sha1(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:16]
    out_dir = project.root / "cache" / "stills"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{src.stem[:40]}-{key}.mp4"
    if out.exists():
        return out

    img = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if img is None:
        raise ProjectError(f"Can't read image {src}.")
    H, W = img.shape[:2]
    ow, oh = size
    fx, fy = focus_xy or focus_point(img, focus)
    z0, z1, dx, dy = plan_move(move, amount)
    base_w = min(W, H * ow / oh)  # largest crop of the output shape at zoom 1
    n = max(2, round(fps * duration))
    tmp = out.with_suffix(".part.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{ow}x{oh}", "-r", f"{fps:.6f}", "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "16", "-pix_fmt", "yuv420p", "-f", "mp4", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        assert proc.stdin
        for i in range(n):
            p = i / (n - 1)
            e = p * p * (3 - 2 * p)  # ease in and out
            zoom = z0 + (z1 - z0) * e
            cw = base_w / zoom
            ch = cw * oh / ow
            cx = min(max(fx * W + dx * W * e, cw / 2), W - cw / 2)
            cy = min(max(fy * H + dy * H * e, ch / 2), H - ch / 2)
            s = ow / cw
            m = np.array([[s, 0, -(cx - cw / 2) * s], [0, s, -(cy - ch / 2) * s]], dtype=np.float64)
            frame = cv2.warpAffine(img, m, (ow, oh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        if proc.wait() != 0:
            raise ProjectError(f"FFmpeg failed to encode the pan-and-zoom clip for {src.name}.")
    except BaseException:
        proc.kill()
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(out)
    return out
