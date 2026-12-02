"""Describe a media file in the few fields the editor needs."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from . import ffmpeg


class MediaInfo(BaseModel):
    path: str
    duration: float
    has_video: bool
    has_audio: bool
    width: int | None = None
    height: int | None = None
    fps: str | None = None  # exact rational, e.g. "30000/1001"
    variable_frame_rate: bool = False
    rotation: int = 0
    video_codec: str | None = None
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    size_bytes: int = 0

    @property
    def fps_fraction(self) -> Fraction:
        return Fraction(self.fps) if self.fps else Fraction(30)

    @property
    def display_size(self) -> tuple[int, int] | None:
        """Width and height as seen by viewers, after rotation metadata."""
        if self.width is None or self.height is None:
            return None
        if self.rotation % 180:
            return self.height, self.width
        return self.width, self.height

    def summary(self) -> str:
        parts = [f"{self.duration:.2f}s"]
        if self.has_video and self.display_size:
            w, h = self.display_size
            fps = float(self.fps_fraction)
            parts.append(f"{w}x{h} @ {fps:.3g} fps" + (" (variable)" if self.variable_frame_rate else ""))
        if self.has_audio:
            parts.append(f"audio {self.sample_rate} Hz x{self.channels}")
        else:
            parts.append("no audio")
        return ", ".join(parts)


def _rate(text: str | None) -> Fraction | None:
    if not text or text in ("0/0", "0"):
        return None
    try:
        value = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return None
    return value if value > 0 else None


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            return int(round(float(side["rotation"]))) % 360
    tag = (stream.get("tags") or {}).get("rotate")
    return int(tag) % 360 if tag else 0


def inspect(path: str | Path) -> MediaInfo:
    data = ffmpeg.probe(path)
    streams = data.get("streams", [])
    video = next(
        (s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})

    durations = [float(x) for x in (fmt.get("duration"), video and video.get("duration"), audio and audio.get("duration")) if x]
    info = MediaInfo(
        path=str(path),
        duration=max(durations) if durations else 0.0,
        has_video=video is not None,
        has_audio=audio is not None,
        size_bytes=int(fmt.get("size") or 0),
    )
    if video:
        avg = _rate(video.get("avg_frame_rate"))
        real = _rate(video.get("r_frame_rate"))
        fps = avg or real
        info.width, info.height = video.get("width"), video.get("height")
        info.fps = f"{fps.numerator}/{fps.denominator}" if fps else None
        # Phone footage often reports an average rate that differs from the nominal rate.
        info.variable_frame_rate = bool(avg and real and abs(float(avg) - float(real)) > 0.01 * float(real))
        info.rotation = _rotation(video)
        info.video_codec = video.get("codec_name")
    if audio:
        info.audio_codec = audio.get("codec_name")
        info.sample_rate = int(audio.get("sample_rate") or 0) or None
        info.channels = audio.get("channels")
    return info
