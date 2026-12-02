"""Run ffmpeg and ffprobe safely.

Every call uses an argument list (never a shell string), only allows local
file inputs, and turns failures into readable errors.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path

# Inputs may only come from local files or pipes, never from network URLs.
PROTOCOLS = ["-protocol_whitelist", "file,pipe,fd"]


class FFmpegError(RuntimeError):
    """ffmpeg or ffprobe failed or is missing."""


def binary(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise FFmpegError(f"{name} is not installed or not on PATH. Install FFmpeg and try again.")
    return path


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def run(args: Sequence[str | Path], *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg with the given arguments (without the leading 'ffmpeg')."""
    cmd = [binary("ffmpeg"), "-hide_banner", "-nostdin", *PROTOCOLS, *map(str, args)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError(f"ffmpeg timed out after {timeout}s") from exc
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg failed (exit {proc.returncode}):\n{_tail(proc.stderr)}")
    return proc


def probe(path: str | Path) -> dict:
    """Return ffprobe's JSON description of a media file."""
    cmd = [
        binary("ffprobe"), "-v", "error", *PROTOCOLS,
        "-print_format", "json", "-show_format", "-show_streams", str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe could not read {path}:\n{_tail(proc.stderr)}")
    return json.loads(proc.stdout)


_PROGRESS_TIME = re.compile(r"^out_time_us=(\d+)$")


def run_with_progress(
    args: Sequence[str | Path],
    total_seconds: float,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> None:
    """Run ffmpeg, reporting progress as a fraction from 0 to 1."""
    cmd = [
        binary("ffmpeg"), "-hide_banner", "-nostdin", *PROTOCOLS,
        "-progress", "pipe:1", "-nostats", *map(str, args),
    ]
    stderr_lines: list[str] = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        import threading

        def drain() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line)
                del stderr_lines[:-40]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if should_cancel and should_cancel():
                    raise FFmpegError("cancelled")
                match = _PROGRESS_TIME.match(line.strip())
                if match and on_progress and total_seconds > 0:
                    on_progress(min(1.0, int(match.group(1)) / 1e6 / total_seconds))
        except BaseException:
            proc.kill()  # stop ffmpeg if we were cancelled or anything went wrong
            raise
        proc.wait()
        reader.join(timeout=5)
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg failed (exit {proc.returncode}):\n{_tail(''.join(stderr_lines))}")


@cache
def has_encoder(name: str) -> bool:
    try:
        out = run(["-encoders"]).stdout
    except FFmpegError:
        return False
    return any(line.split()[1:2] == [name] for line in out.splitlines() if line.startswith(" "))


@cache
def gpu_h264_works() -> bool:
    """True if NVENC is listed AND can actually encode on this machine."""
    if not has_encoder("h264_nvenc"):
        return False
    try:
        run(["-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2", "-c:v", "h264_nvenc", "-f", "null", "-"], timeout=30)
        return True
    except FFmpegError:
        return False
