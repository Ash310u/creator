"""Suggest and export thumbnails.

Candidates are scored on sharpness, exposure, colour and whether a face is
visible and large; Claude sees the best ones as a contact sheet and picks.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import analysis, faces, ffmpeg, frames, stills
from .project import Project, ProjectError

SIMILAR = 18.0  # mean grey-level difference below which two candidate frames count as the same shot

SIZES = {"16:9": (1280, 720), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}


def _grab(path: str, t: float, width: int | None = None) -> np.ndarray:
    if stills.is_image(path):  # a still image: no seeking
        with Image.open(path) as im:
            im = im.convert("RGB")
            if width:
                im = im.resize((width, max(2, round(im.height * width / im.width))))
            return np.array(im)
    vf = ["-vf", f"scale={width}:-2"] if width else []
    proc = subprocess.run(
        [ffmpeg.binary("ffmpeg"), "-hide_banner", "-loglevel", "error", *ffmpeg.PROTOCOLS, "-ss", f"{t:.3f}", "-i", path,
         "-frames:v", "1", *vf, "-f", "image2pipe", "-vcodec", "png", "-"],
        capture_output=True, check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ProjectError(f"Could not read a frame at {t:.2f}s.")
    import io

    return np.array(Image.open(io.BytesIO(proc.stdout)).convert("RGB"))


def score(rgb: np.ndarray) -> tuple[float, dict[str, float]]:
    import cv2

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sharp = min(1.0, cv2.Laplacian(gray, cv2.CV_64F).var() / 500)
    mean = gray.mean() / 255
    exposure = 1 - min(1.0, abs(mean - 0.5) * 2.2)
    r, g, b = (rgb[..., i].astype(float) for i in range(3))
    rg, yb = r - g, 0.5 * (r + g) - b
    colour = min(1.0, (math.hypot(rg.std(), yb.std()) + 0.3 * math.hypot(rg.mean(), yb.mean())) / 80)
    found = faces.detect_in_frame(rgb[..., ::-1].copy())
    face = 0.0
    if found:
        _, _, _, h, conf = max(found, key=lambda f: f[2] * f[3])
        face = min(1.0, (h / rgb.shape[0]) / 0.35) * min(1.0, conf)
    total = 0.35 * sharp + 0.2 * exposure + 0.15 * colour + 0.3 * face
    return total, {"sharp": sharp, "exposure": exposure, "colour": colour, "face": face}


def _video(project: Project, source: str, render: str | None):
    """(path, info, label) of a source or of a rendered file."""
    if render:
        path = project.render_file(render)
        from . import media

        return str(path), media.inspect(path), path.stem
    src = project.source(source)
    return src.path, src.info, source


def suggest(project: Project, source: str = "A", count: int = 8, interval: float = 10.0,
            render: str | None = None) -> tuple[list[Path], str]:
    path, info, label = _video(project, source, render)
    if not info.has_video:
        raise ProjectError("This video has no picture.")
    if render:
        step = max(interval / 4, info.duration / 80)
        picks = [frames.Pick(round(step * (i + 0.5), 3), "") for i in range(int(info.duration / step))]
    else:
        picks = frames.overview_times(analysis.shots(project, source), interval)[:80]
    import cv2

    scored = []
    for p in picks:
        try:
            rgb = _grab(path, p.time, 480)
        except ProjectError:
            continue
        s, parts = score(rgb)
        tiny = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (32, 18), interpolation=cv2.INTER_AREA).astype(float)
        scored.append((s, p.time, parts, tiny))
    scored.sort(key=lambda x: x[0], reverse=True)
    # Prefer variety: skip frames that look almost the same as one already chosen.
    best: list = []
    for cand in scored:
        if all(np.abs(cand[3] - b[3]).mean() > SIMILAR for b in best):
            best.append(cand)
        if len(best) == count:
            break
    best = [b[:3] for b in best]
    labelled = [frames.Pick(t, f"#{n} {s:.2f}") for n, (s, t, _) in enumerate(best, start=1)]
    sheets = frames.make_sheets(path, info, labelled, project.frames_dir(), f"{label}-thumbnail-candidates")
    lines = [f"Best {len(best)} of {len(scored)} candidate frames (score 0-1: sharpness, exposure, colour, face):"]
    lines += [f"  #{n} {frames.fmt_time(t)} ({t:.2f}s) score {s:.2f} - " + ", ".join(f"{k} {v:.2f}" for k, v in parts.items())
              for n, (s, t, parts) in enumerate(best, start=1)]
    return sheets, "\n".join(lines)


def export(project: Project, time: float, source: str = "A", aspect: str = "16:9", text: str | None = None,
           text_color: str = "#FFFFFF", text_position: str = "bottom", render: str | None = None) -> tuple[Path, str | None]:
    if aspect not in SIZES:
        raise ProjectError(f"aspect must be one of {', '.join(SIZES)}")
    path, _, label = _video(project, source, render)
    source = label
    rgb = _grab(path, time)
    h, w = rgb.shape[:2]
    tw, th = SIZES[aspect]
    target = tw / th
    # Crop to the thumbnail shape, centred on the main face if there is one.
    cx, cy = w / 2, h / 2
    found = faces.detect_in_frame(rgb[..., ::-1].copy())
    if found:
        x, y, fw, fh, _ = max(found, key=lambda f: f[2] * f[3])
        cx, cy = x + fw / 2, y + fh / 2
    if w / h > target:
        cw, ch = round(h * target), h
    else:
        cw, ch = w, round(w / target)
    x0 = int(min(max(0, cx - cw / 2), w - cw))
    y0 = int(min(max(0, cy - ch / 2), h - ch))
    img = Image.fromarray(rgb[y0:y0 + ch, x0:x0 + cw]).resize((tw, th), Image.LANCZOS)

    if text:
        draw = ImageDraw.Draw(img)
        size = th // 9 if aspect == "16:9" else th // 14
        font = frames._font(size)
        lines = text.replace("\\N", "\n").replace("\\n", "\n").upper().split("\n")
        heights = [draw.textbbox((0, 0), line, font=font)[3] for line in lines]
        total = sum(heights) + (len(lines) - 1) * size // 4
        top = {"top": th * 0.06, "center": (th - total) / 2, "bottom": th - total - th * 0.08}[text_position]
        for line, lh in zip(lines, heights, strict=True):
            lw = draw.textbbox((0, 0), line, font=font)[2]
            draw.text(((tw - lw) / 2, top), line, font=font, fill=text_color, stroke_width=max(3, size // 12), stroke_fill="#000000")
            top += lh + size // 4

    out_dir = project.root / "thumbnails"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"thumb-{source}-{time:.2f}s-{aspect.replace(':', 'x')}.jpg"
    n = 2
    while out.exists():
        out = out.with_name(f"thumb-{source}-{time:.2f}s-{aspect.replace(':', 'x')}-{n}.jpg")
        n += 1
    img.save(out, quality=92)
    upscale = tw / cw
    note = f"The frame was enlarged {upscale:.1f}x, so it may look soft." if upscale > 1.5 else None
    return out, note
