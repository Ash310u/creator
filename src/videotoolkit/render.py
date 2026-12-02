"""Render a recipe version to a video file.

The whole edit becomes one FFmpeg command that reads the original footage,
so every output is encoded exactly once and tweaks never lose quality.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from . import ffmpeg, media, timeline
from .project import Project, ProjectError

FADE = 0.012  # seconds of audio fade at every cut, to avoid clicks


@dataclass(frozen=True)
class Preset:
    name: str
    summary: str
    max_width: int | None
    max_height: int | None
    crf: int
    x264_preset: str
    audio_bitrate: str


PRESETS: dict[str, Preset] = {
    p.name: p
    for p in [
        Preset("preview", "Fast low-resolution check (up to 480p).", 854, 480, 30, "veryfast", "96k"),
        Preset("youtube_1080p", "YouTube upload, up to 1920x1080, high quality.", 1920, 1080, 18, "medium", "192k"),
        Preset("youtube_4k", "YouTube upload, up to 3840x2160.", 3840, 2160, 18, "medium", "192k"),
        Preset("master", "Source resolution, very high quality, for archiving or further editing.", None, None, 14, "slow", "320k"),
    ]
}

ENCODERS = ["auto", "cpu", "gpu"]


class RenderResult(BaseModel):
    path: str
    preset: str
    version: int
    duration: float
    size_mb: float
    width: int
    height: int
    encoder: str
    seconds_taken: float
    warnings: list[str]

    def summary(self) -> str:
        text = (
            f"Rendered version {self.version} with preset '{self.preset}': {self.path}\n"
            f"{self.duration:.2f}s, {self.width}x{self.height}, {self.size_mb:.1f} MB, "
            f"encoder {self.encoder}, took {self.seconds_taken:.1f}s"
        )
        if self.warnings:
            text += "\nWarnings:\n" + "\n".join(f"- {w}" for w in self.warnings)
        return text


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def canvas_size(project: Project, preset: Preset) -> tuple[int, int]:
    """Output size: the first video source's display size, scaled down to fit the preset."""
    for src in project.data.sources.values():
        if src.info.has_video and src.info.display_size:
            w, h = src.info.display_size
            break
    else:
        w, h = 1280, 720
    scale = 1.0
    if preset.max_width and preset.max_height:
        # Fit within the box in either orientation, so vertical footage isn't squashed.
        box_w, box_h = (preset.max_width, preset.max_height) if w >= h else (preset.max_height, preset.max_width)
        scale = min(1.0, box_w / w, box_h / h)
    return _even(w * scale), _even(h * scale)


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while (candidate := path.with_name(f"{path.stem}-{n}{path.suffix}")).exists():
        n += 1
    return candidate


def build_command(project: Project, tl: timeline.Timeline, preset: Preset, encoder: str, out: Path, script: Path) -> list[str]:
    if not tl.segments:
        raise ProjectError("Nothing to render: every part of the footage has been cut.")
    w, h = canvas_size(project, preset)
    fps = tl.fps
    fps_text = f"{fps.numerator}/{fps.denominator}"

    used = list(dict.fromkeys(s.source for s in tl.segments))
    index = {sid: i for i, sid in enumerate(used)}
    count = {sid: sum(1 for s in tl.segments if s.source == sid) for sid in used}

    lines: list[str] = []
    for sid in used:
        info = project.source(sid).info
        i, n = index[sid], count[sid]
        if info.has_video:
            lines.append(
                f"[{i}:v:0]fps={fps_text},scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p,split={n}"
                + "".join(f"[v{sid}_{k}]" for k in range(n))
            )
        if info.has_audio:
            lines.append(
                f"[{i}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit={n}"
                + "".join(f"[a{sid}_{k}]" for k in range(n))
            )

    concat_inputs = []
    seen = {sid: 0 for sid in used}
    for j, seg in enumerate(tl.segments):
        info = project.source(seg.source).info
        k = seen[seg.source]
        seen[seg.source] += 1
        dur = seg.end - seg.start
        if info.has_video:
            lines.append(f"[v{seg.source}_{k}]trim=start={seg.start:.6f}:end={seg.end:.6f},setpts=PTS-STARTPTS[v{j}]")
        else:
            lines.append(f"color=c=black:s={w}x{h}:r={fps_text}:d={dur:.6f},format=yuv420p,setsar=1[v{j}]")
        if info.has_audio:
            fade = min(FADE, dur / 4)
            lines.append(
                f"[a{seg.source}_{k}]atrim=start={seg.start:.6f}:end={seg.end:.6f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:d={fade:.4f},afade=t=out:st={max(0.0, dur - fade):.6f}:d={fade:.4f}[a{j}]"
            )
        else:
            lines.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.6f},aformat=sample_fmts=fltp[a{j}]")
        concat_inputs.append(f"[v{j}][a{j}]")
    lines.append("".join(concat_inputs) + f"concat=n={len(tl.segments)}:v=1:a=1[vout][aout]")
    script.write_text(";\n".join(lines))

    args: list[str] = []
    for sid in used:
        args += ["-i", project.source(sid).path]
    args += ["-/filter_complex", str(script), "-map", "[vout]", "-map", "[aout]"]
    if encoder == "gpu":
        args += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(preset.crf + 1), "-b:v", "0"]
    else:
        args += ["-c:v", "libx264", "-preset", preset.x264_preset, "-crf", str(preset.crf)]
    args += [
        "-pix_fmt", "yuv420p", "-r", fps_text,
        "-c:a", "aac", "-b:a", preset.audio_bitrate, "-ar", "48000",
        "-movflags", "+faststart", "-n", str(out),
    ]
    return args


def choose_encoder(requested: str) -> str:
    if requested not in ENCODERS:
        raise ProjectError(f"Unknown encoder '{requested}'. Choose one of: {', '.join(ENCODERS)}")
    if requested == "gpu" and not ffmpeg.gpu_h264_works():
        raise ProjectError("GPU encoding (NVENC) is not available on this machine. Use encoder 'cpu' or 'auto'.")
    if requested == "auto":
        return "gpu" if ffmpeg.gpu_h264_works() else "cpu"
    return requested


def render(
    project: Project,
    preset_name: str = "preview",
    version: int | None = None,
    encoder: str = "auto",
    progress: Callable[[float], None] | None = None,
) -> RenderResult:
    if preset_name not in PRESETS:
        raise ProjectError(f"Unknown preset '{preset_name}'. Presets: {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    changed = project.changed_sources()
    if changed:
        raise ProjectError(f"Source file(s) {', '.join(changed)} changed or went missing since the project was created.")
    ver = project.load_version(version)
    tl = timeline.compile_version(project, ver)
    enc = choose_encoder(encoder)
    out = _unique(project.renders_dir() / f"v{ver.version:04d}-{preset.name}.mp4")

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="vtk-") as tmp:
        script = Path(tmp) / "graph.txt"
        args = build_command(project, tl, preset, enc, out, script)
        try:
            ffmpeg.run_with_progress(args, tl.duration, progress)
        except BaseException:
            out.unlink(missing_ok=True)  # never leave a half-written render behind
            raise

    info = media.inspect(out)
    warnings = list(tl.warnings) + sync_warnings(out, tl.fps)
    w, h = info.display_size or (0, 0)
    return RenderResult(
        path=str(out), preset=preset.name, version=ver.version, duration=round(info.duration, 3),
        size_mb=round(info.size_bytes / 1e6, 2), width=w, height=h, encoder=enc,
        seconds_taken=round(time.time() - started, 1), warnings=warnings,
    )


def sync_warnings(path: Path, fps: Fraction) -> list[str]:
    """Warn if the audio and video streams differ in length by more than a frame."""
    data = ffmpeg.probe(path)
    durs = {s["codec_type"]: float(s.get("duration") or 0) for s in data.get("streams", [])}
    if "video" in durs and "audio" in durs:
        diff = abs(durs["video"] - durs["audio"])
        if diff > 1.5 / float(fps) + 0.03:  # AAC adds up to ~21 ms of padding
            return [f"Audio and video lengths differ by {diff * 1000:.0f} ms."]
    return []
