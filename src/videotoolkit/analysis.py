"""Analyse source footage. Every result is cached in the project folder.

Cache files are keyed by the source fingerprint and the settings used, so
changing a setting re-runs the analysis and an unchanged request is instant.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import ffmpeg
from .project import Project

Progress = Callable[[float], None]


def _cache_file(project: Project, sid: str, kind: str, settings: dict[str, Any]) -> Path:
    src = project.source(sid)
    key = hashlib.sha1(json.dumps([src.fingerprint, settings], sort_keys=True).encode()).hexdigest()[:10]
    return project.cache_dir(sid) / f"{kind}-{key}.json"


def _cached(project: Project, sid: str, kind: str, settings: dict[str, Any], compute: Callable[[], Any]) -> Any:
    path = _cache_file(project, sid, kind, settings)
    if path.exists():
        return json.loads(path.read_text())
    result = compute()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result))
    tmp.replace(path)
    return result


def has_cached(project: Project, sid: str, kind: str, settings: dict[str, Any]) -> bool:
    return _cache_file(project, sid, kind, settings).exists()


# ---- silences ---------------------------------------------------------------

_SIL_START = re.compile(r"silence_start: (-?[\d.]+)")
_SIL_END = re.compile(r"silence_end: (-?[\d.]+)")


def silences(project: Project, sid: str, threshold_db: float = -35.0, min_silence: float = 0.5) -> list[list[float]]:
    """Ranges [start, end] (seconds) quieter than `threshold_db` for at least `min_silence`."""
    src = project.source(sid)
    if not src.info.has_audio:
        return []
    settings = {"threshold_db": threshold_db, "min_silence": min_silence}

    def compute() -> list[list[float]]:
        out = ffmpeg.run([
            "-i", src.path, "-vn", "-sn",
            "-af", f"silencedetect=noise={threshold_db}dB:d={min_silence}", "-f", "null", "-",
        ]).stderr
        ranges: list[list[float]] = []
        start: float | None = None
        for line in out.splitlines():
            if m := _SIL_START.search(line):
                start = max(0.0, float(m.group(1)))
            elif (m := _SIL_END.search(line)) and start is not None:
                ranges.append([round(start, 3), round(float(m.group(1)), 3)])
                start = None
        if start is not None:  # silent until the end
            ranges.append([round(start, 3), round(src.info.duration, 3)])
        return ranges

    return _cached(project, sid, "silences", settings, compute)


# ---- loudness ---------------------------------------------------------------


def loudness(project: Project, sid: str) -> dict[str, float] | None:
    """Integrated loudness (LUFS), loudness range (LU) and true peak (dBTP)."""
    src = project.source(sid)
    if not src.info.has_audio:
        return None

    def compute() -> dict[str, float]:
        err = ffmpeg.run([
            "-i", src.path, "-vn", "-sn", "-af", "loudnorm=I=-14:TP=-1:LRA=11:print_format=json", "-f", "null", "-",
        ]).stderr
        block = err[err.rindex("{"): err.rindex("}") + 1]
        data = json.loads(block)

        def num(key: str) -> float:
            value = float(data[key])
            return round(value, 1) if value > -1e9 else -70.0  # -inf for pure silence

        return {"integrated_lufs": num("input_i"), "range_lu": num("input_lra"), "true_peak_db": num("input_tp")}

    return _cached(project, sid, "loudness", {}, compute)


# ---- shots ------------------------------------------------------------------


def shots(project: Project, sid: str, sensitivity: float = 3.0, min_shot: float = 0.5) -> list[list[float]]:
    """Shot boundaries as [start, end] ranges, using PySceneDetect's adaptive detector.

    Lower `sensitivity` finds more cuts (it is the detector's adaptive threshold).
    """
    src = project.source(sid)
    if not src.info.has_video:
        return [[0.0, round(src.info.duration, 3)]]
    settings = {"sensitivity": sensitivity, "min_shot": min_shot}

    def compute() -> list[list[float]]:
        from scenedetect import AdaptiveDetector, detect

        fps = float(src.info.fps_fraction)
        detector = AdaptiveDetector(adaptive_threshold=sensitivity, min_scene_len=max(1, round(min_shot * fps)))
        scenes = detect(src.path, detector, show_progress=False)
        if not scenes:
            return [[0.0, round(src.info.duration, 3)]]
        return [[round(a.seconds, 3), round(b.seconds, 3)] for a, b in scenes]

    return _cached(project, sid, "shots", settings, compute)


# ---- transcript -------------------------------------------------------------

_GPU_FAILED = False  # set after the GPU fails once, so later runs go straight to the CPU

TRANSCRIBE_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]


def _decode_audio_16k(path: str):
    """Decode the first audio stream to 16 kHz mono float32 samples, as Whisper expects."""
    import subprocess

    import numpy as np

    cmd = [
        ffmpeg.binary("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", *ffmpeg.PROTOCOLS,
        "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        raise ffmpeg.FFmpegError(f"Could not decode audio from {path}: {proc.stderr.decode(errors='replace')[-500:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def _run_whisper(model: str, path: str, language: str | None, duration: float, progress: Progress | None):
    """Transcribe on the GPU if possible, otherwise on the CPU."""
    from faster_whisper import WhisperModel

    global _GPU_FAILED
    audio = _decode_audio_16k(path)
    attempts = [("cpu", "int8")] if _GPU_FAILED else [("cuda", "float16"), ("cpu", "int8")]
    for device, compute_type in attempts:
        try:
            whisper = WhisperModel(model, device=device, compute_type=compute_type)
            segs, info = whisper.transcribe(audio, language=language, word_timestamps=True, vad_filter=True)
            return list(_with_progress(segs, duration, progress)), info, device
        except Exception:
            # No usable GPU, or CUDA libraries missing at run time: use the CPU from now on.
            if device == "cpu":
                raise
            _GPU_FAILED = True
    raise AssertionError("unreachable")


def gpu_transcription_failed() -> bool:
    return _GPU_FAILED


def transcript(
    project: Project, sid: str, model: str = "small", language: str | None = None, progress: Progress | None = None,
) -> dict[str, Any]:
    """Speech to text with word timings.

    Result: {"language", "device", "segments": [{"id","start","end","text","words":[[word,start,end],...]}]}
    """
    src = project.source(sid)
    if not src.info.has_audio:
        return {"language": None, "device": None, "segments": []}
    if model not in TRANSCRIBE_MODELS:
        raise ValueError(f"Unknown model '{model}'. Choose one of: {', '.join(TRANSCRIBE_MODELS)}")
    settings = {"model": model, "language": language}

    def compute() -> dict[str, Any]:
        segs, info, device = _run_whisper(model, src.path, language, src.info.duration, progress)
        out = []
        for i, s in enumerate(segs):
            words = [[w.word.strip(), round(w.start, 3), round(w.end, 3)] for w in (s.words or []) if w.word.strip()]
            out.append({"id": i, "start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(), "words": words})
        return {
            "language": info.language, "device": device, "model": model,
            "source_fingerprint": src.fingerprint, "segments": out,
        }

    return _cached(project, sid, "transcript", settings, compute)


def _with_progress(segments, duration: float, progress: Progress | None):
    for seg in segments:
        if progress and duration > 0:
            progress(min(1.0, seg.end / duration))
        yield seg


def latest_transcript(project: Project, sid: str) -> dict[str, Any] | None:
    """The most recently made transcript for a source, whatever model made it."""
    src = project.source(sid)
    files = sorted(project.cache_dir(sid).glob("transcript-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files:
        data = json.loads(f.read_text())
        if data.get("source_fingerprint") == src.fingerprint:
            return data
    return None


def words(project: Project, sid: str) -> list[list]:
    t = latest_transcript(project, sid)
    if not t:
        return []
    return [w for seg in t["segments"] for w in seg["words"]]
