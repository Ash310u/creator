"""Pick frames for Claude to look at and pack them into labelled contact sheets.

Claude never sees every frame. The default "overview" takes one frame from
the middle of each shot, plus one every `interval` seconds inside long shots.
"around" gives dense frames near one moment, e.g. to inspect a cut.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import analysis, ffmpeg, media
from .project import Project, ProjectError

TILE_LONG_SIDE = 320
COLS, ROWS = 4, 4


@dataclass
class Pick:
    time: float
    label: str


def overview_times(shots: list[list[float]], interval: float) -> list[Pick]:
    picks = []
    for n, (a, b) in enumerate(shots, start=1):
        length = b - a
        count = max(1, math.ceil(length / interval))
        for i in range(count):
            t = a + length * (i + 0.5) / count
            picks.append(Pick(round(t, 3), f"shot {n}" if count == 1 else f"shot {n}.{i + 1}"))
    return picks


def around_times(center: float, window: float, per_second: float, duration: float) -> list[Pick]:
    start, end = max(0.0, center - window), min(duration, center + window)
    count = max(1, int(round((end - start) * per_second)))
    step = (end - start) / count
    return [Pick(round(start + step * (i + 0.5), 3), "") for i in range(count)]


def fmt_time(t: float) -> str:
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m}:{s:04.1f}"


@cache
def _font(size: int):
    for name in ("DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        import subprocess

        path = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"], capture_output=True, text=True, timeout=5).stdout
        if path:
            return ImageFont.truetype(path, size)
    except (OSError, subprocess.SubprocessError):
        pass
    return ImageFont.load_default(size=size)


def _extract(path: str, t: float, out: Path, tile: tuple[int, int]) -> Path:
    w, h = tile
    ffmpeg.run([
        "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1", "-an", "-sn",
        "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
        "-q:v", "3", "-y", str(out),
    ], timeout=60)
    return out


def tile_size(info: media.MediaInfo) -> tuple[int, int]:
    w, h = info.display_size or (16, 9)
    if w >= h:
        return TILE_LONG_SIDE, max(2, round(TILE_LONG_SIDE * h / w / 2) * 2)
    return max(2, round(TILE_LONG_SIDE * w / h / 2) * 2), TILE_LONG_SIDE


def make_sheets(video_path: str, info: media.MediaInfo, picks: list[Pick], out_dir: Path, prefix: str) -> list[Path]:
    """Extract the picked frames and lay them out 4x4 with time labels."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tile = tile_size(info)
    last = max(0.0, info.duration - 0.05)
    tmp = out_dir / f".{prefix}-tiles"
    tmp.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        files = list(pool.map(lambda ip: _extract(video_path, min(ip[1].time, last), tmp / f"{ip[0]:04d}.jpg", tile), enumerate(picks)))

    font = _font(max(12, tile[1] // 11))
    sheets = []
    per_sheet = COLS * ROWS
    for s in range(math.ceil(len(picks) / per_sheet)):
        chunk = list(zip(picks[s * per_sheet:(s + 1) * per_sheet], files[s * per_sheet:(s + 1) * per_sheet], strict=True))
        rows = math.ceil(len(chunk) / COLS)
        sheet = Image.new("RGB", (tile[0] * COLS + 2 * (COLS - 1), tile[1] * rows + 2 * (rows - 1)), (20, 20, 20))
        draw = ImageDraw.Draw(sheet)
        for i, (pick, f) in enumerate(chunk):
            x, y = (i % COLS) * (tile[0] + 2), (i // COLS) * (tile[1] + 2)
            with Image.open(f) as im:
                sheet.paste(im.convert("RGB"), (x, y))
            text = fmt_time(pick.time) + (f"  {pick.label}" if pick.label else "")
            box = draw.textbbox((x + 4, y + 4), text, font=font)
            draw.rectangle((box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2), fill=(0, 0, 0))
            draw.text((x + 4, y + 4), text, font=font, fill=(255, 235, 0))
        path = out_dir / f"{prefix}-{s + 1:02d}.jpg"
        sheet.save(path, quality=82)
        sheets.append(path)
    for f in files:
        f.unlink(missing_ok=True)
    tmp.rmdir()
    return sheets


def frames(
    project: Project,
    source: str = "A",
    mode: str = "overview",
    interval: float = 30.0,
    center: float | None = None,
    window: float = 1.0,
    per_second: float = 4.0,
    times: list[float] | None = None,
    render_path: str | None = None,
    max_frames: int = 64,
) -> tuple[list[Path], list[Pick]]:
    """Return contact sheets and the frames they contain."""
    if render_path:
        path = Path(render_path).resolve()
        if not path.is_relative_to(project.renders_dir().resolve()):
            raise ProjectError("render_path must be a file in this project's renders folder.")
        video, info, name = str(path), media.inspect(path), path.stem
    else:
        src = project.source(source)
        video, info, name = src.path, src.info, source
    if not info.has_video:
        raise ProjectError("This media has no video to show.")

    if mode == "overview":
        if render_path:
            shots = [[0.0, info.duration]]
            picks = overview_times(shots, min(interval, max(1.0, info.duration / 16)))
        else:
            picks = overview_times(analysis.shots(project, source), interval)
    elif mode == "around":
        if center is None:
            raise ProjectError("mode 'around' needs a center time.")
        picks = around_times(center, window, per_second, info.duration)
    elif mode == "at":
        if not times:
            raise ProjectError("mode 'at' needs a list of times.")
        picks = [Pick(round(t, 3), "") for t in times if 0 <= t <= info.duration]
    else:
        raise ProjectError("mode must be 'overview', 'around' or 'at'.")

    total = len(picks)
    if total > max_frames:  # thin out evenly rather than cutting off the end
        step = total / max_frames
        picks = [picks[int(i * step)] for i in range(max_frames)]
    if mode == "overview":
        tag = f"overview-{interval:g}s"
    elif mode == "around":
        tag = f"around-{center:g}s"
    else:
        tag = "at"
    sheets = make_sheets(video, info, picks, project.frames_dir(), f"{name}-{tag}")
    return sheets, picks
