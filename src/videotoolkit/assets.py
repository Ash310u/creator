"""Make the raw material a video needs, so Claude doesn't have to write scripts for it.

- narrate: speech from a script with Kokoro (Apache-2.0 weights). Kokoro's runtime
  package pulls in GPL-licensed phonemizer and espeak-ng, so it runs as a separate
  program in its own environment and is never imported here.
- music_bed: an original ambient score in one of a few moods, generated in code.
- end_card: a still card (title, subtitle, credits) as a short silent video.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import ffmpeg, frames, paths
from .project import ProjectError
from .script import MARKER

Progress = Callable[[float], None] | None

KOKORO_PACKAGE = "kokoro-onnx==0.6.1"
KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
VOICES = {
    "bm_george": "British male, calm (documentary)", "bm_lewis": "British male, deeper",
    "bf_emma": "British female", "af_heart": "American female, warm", "af_bella": "American female, bright",
    "am_michael": "American male", "am_adam": "American male, deeper",
}
MOODS = ["calm", "uplifting", "tense", "warm"]
CARD_BACKGROUND = "#1C2230"  # dark navy: reads as a designed card, and isn't flagged as black video


def unique(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while (c := path.with_name(f"{path.stem}-{n}{path.suffix}")).exists():
        n += 1
    return c


def out_path(out: str | None, default_name: str) -> Path:
    p = paths.resolve(out) if out else paths.resolve(Path("assets") / default_name)
    p.parent.mkdir(parents=True, exist_ok=True)
    return unique(p)


# ---- narration -----------------------------------------------------------------------------


def script_paragraphs(text: str) -> list[list[str]]:
    """Spoken sentences grouped by paragraph: markers and '#' note lines removed."""
    paragraphs = []
    for block in re.split(r"\n\s*\n", text):
        lines = [MARKER.sub("", ln).strip() for ln in block.splitlines() if not ln.lstrip().startswith("#")]
        joined = re.sub(r"\s+", " ", " ".join(ln for ln in lines if ln)).strip()
        if joined:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", joined) if s.strip()]
            paragraphs.append(sentences)
    return paragraphs


def kokoro_dir() -> Path:
    d = Path(os.environ.get("VTK_KOKORO_DIR") or Path.home() / ".cache" / "videotoolkit" / "kokoro")
    d.mkdir(parents=True, exist_ok=True)
    for name, url in KOKORO_FILES.items():
        f = d / name
        if not f.exists():
            tmp = f.with_suffix(".part")
            req = urllib.request.Request(url, headers={"User-Agent": "video-toolkit"})
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as fh:
                shutil.copyfileobj(r, fh)
            tmp.replace(f)
    return d


def narrate(text: str, out: str | None = None, voice: str = "bm_george", speed: float = 1.0, lang: str = "en-gb",
            sentence_pause: float = 0.45, paragraph_pause: float = 1.15, as_video: bool = True,
            size: tuple[int, int] = (1920, 1080), background: str = "#000000", progress: Progress = None) -> tuple[Path, float]:
    paragraphs = script_paragraphs(text)
    if not paragraphs:
        raise ProjectError("The script has no spoken text.")
    if voice not in VOICES:
        raise ProjectError(f"Unknown voice '{voice}'. Voices: " + "; ".join(f"{k} ({v})" for k, v in VOICES.items()))
    if not shutil.which("uv"):
        raise ProjectError("Narration needs 'uv' (https://docs.astral.sh/uv/) to run the speech engine.")
    if not 0.5 <= speed <= 2.0:
        raise ProjectError("speed must be between 0.5 and 2.0.")
    models = kokoro_dir()
    target = out_path(out, "narration.mp4" if as_video else "narration.wav")
    with tempfile.TemporaryDirectory(prefix="vtk-tts-") as tmp:
        wav = Path(tmp) / "narration.wav"
        job = Path(tmp) / "job.json"
        job.write_text(json.dumps({
            "model": str(models / "kokoro-v1.0.onnx"), "voices": str(models / "voices-v1.0.bin"), "voice": voice,
            "speed": speed, "lang": lang, "paragraphs": paragraphs, "sentence_pause": sentence_pause,
            "paragraph_pause": paragraph_pause, "lead_in": 0.6, "out": str(wav),
        }))
        worker = Path(__file__).parent / "workers" / "kokoro_tts.py"
        cmd = ["uv", "run", "--no-project", "--quiet", "--with", KOKORO_PACKAGE, "python", "-I", str(worker), str(job)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp)
        assert proc.stdout
        for line in proc.stdout:
            if line.startswith("progress ") and progress:
                progress(0.95 * float(line.split()[1]))
        err = proc.stderr.read() if proc.stderr else ""
        if proc.wait() != 0 or not wav.exists():
            raise ProjectError("Speech engine failed: " + err.strip().splitlines()[-1] if err.strip() else "Speech engine failed.")
        with wave.open(str(wav)) as w_:
            seconds = w_.getnframes() / w_.getframerate()
        if as_video:
            w, h = size
            ffmpeg.run(["-f", "lavfi", "-i", f"color=c={background.replace('#', '0x')}:s={w}x{h}:r=30", "-i", str(wav),
                        "-t", f"{seconds:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-movflags", "+faststart", "-n", str(target)])
        else:
            shutil.copy(wav, target)
    return target, seconds


# ---- music --------------------------------------------------------------------------------

_MOOD = {
    # chords (MIDI), seconds per chord, bell level, bass level
    "calm": ([[57, 60, 64], [53, 57, 60], [48, 52, 55], [55, 59, 62]], 8.0, 0.12, 0.6),
    "uplifting": ([[60, 64, 67], [55, 59, 62], [57, 60, 64], [53, 57, 60]], 4.0, 0.16, 0.5),
    "tense": ([[50, 53, 57], [46, 50, 53], [43, 46, 50], [45, 49, 52]], 6.0, 0.06, 0.8),
    "warm": ([[53, 57, 60], [48, 52, 55], [50, 53, 57], [46, 50, 53]], 6.0, 0.10, 0.55),
}


def _hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def music_bed(duration: float, mood: str = "calm", out: str | None = None, seed: int = 7) -> Path:
    """An original pad, bass and soft bell score, with gentle start and end. Free to use anywhere."""
    if mood not in _MOOD:
        raise ProjectError(f"mood must be one of {', '.join(MOODS)}.")
    if not 5 <= duration <= 1800:
        raise ProjectError("duration must be between 5 and 1800 seconds.")
    chords, bar, bell_level, bass_level = _MOOD[mood]
    sr = 48000
    rng = np.random.default_rng(seed)
    n = int(duration * sr)
    t = np.arange(n) / sr
    pad, bass, bells = np.zeros(n), np.zeros(n), np.zeros(n)
    for i in range(int(np.ceil(duration / bar)) + 1):
        chord = chords[i % len(chords)]
        start = i * bar - 1.5
        a, b = max(0, int(start * sr)), min(n, int((start + bar + 3) * sr))
        if a >= b:
            continue
        tt = t[a:b] - start
        env = np.clip(tt / 2.5, 0, 1) * np.clip((bar + 3 - tt) / 2.5, 0, 1)
        for note in chord:
            for octave, gain in ((0, 0.5), (12, 0.25)):
                for detune in (-0.06, 0.06):
                    pad[a:b] += gain * env * np.sin(2 * np.pi * _hz(note + octave + detune) * tt + rng.uniform(0, 6.28))
        bass[a:b] += env * np.sin(2 * np.pi * _hz(chord[0] - 12) * tt)
        for k in range(int(bar)):
            note = chord[k % 3] + 24 + (12 if k % 4 == 3 else 0)
            s = int((i * bar + k) * sr)
            if s >= n:
                break
            length = min(n - s, int(2.5 * sr))
            bt = np.arange(length) / sr
            f = _hz(note)
            tone = np.sin(2 * np.pi * f * bt) + 0.3 * np.sin(2 * np.pi * 2.01 * f * bt)
            bells[s:s + length] += bell_level * tone * np.exp(-bt * 2.2) * np.clip(bt / 0.01, 0, 1)
    mix = 0.35 * pad / 3 + 0.35 * bass_level * bass + bells
    mix *= 0.85 + 0.15 * np.sin(2 * np.pi * t / 32)
    mix *= np.clip(t / 4, 0, 1) * np.clip((duration - t) / 6, 0, 1)
    left, right = mix.copy(), mix.copy()
    for delay, gain in ((0.031, 0.5), (0.067, 0.4), (0.113, 0.3), (0.179, 0.22), (0.271, 0.15)):
        dl, dr = int(delay * sr), int(delay * 1.13 * sr)
        left[dl:] += gain * mix[:-dl]
        right[dr:] += gain * mix[:-dr]
    stereo = np.stack([left, right], axis=1)
    stereo /= max(1e-9, np.abs(stereo).max()) / 0.8
    target = out_path(out, f"music_{mood}.wav")
    with wave.open(str(target), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())
    return target


# ---- end card -----------------------------------------------------------------------------


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        line = ""
        for word in para.split():
            trial = f"{line} {word}".strip()
            if draw.textlength(trial, font=font) <= width or not line:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def end_card(title: str, subtitle: str = "", small: str = "", duration: float = 6.0, size: tuple[int, int] = (1920, 1080),
             background: str = CARD_BACKGROUND, color: str = "#FFFFFF", image: str | None = None, out: str | None = None) -> Path:
    """A still card as a silent video: big title, subtitle and small print (credits), centred."""
    if not 1 <= duration <= 60:
        raise ProjectError("duration must be between 1 and 60 seconds.")
    w, h = size
    card = Image.new("RGB", (w, h), background)
    if image:
        with Image.open(paths.resolve(image, must_exist=True)) as im:
            bg = im.convert("RGB")
            scale = max(w / bg.width, h / bg.height)
            bg = bg.resize((round(bg.width * scale), round(bg.height * scale)))
            left, top = (bg.width - w) // 2, (bg.height - h) // 2
            card = Image.blend(bg.crop((left, top, left + w, top + h)).filter(ImageFilter.GaussianBlur(18)),
                               Image.new("RGB", (w, h), background), 0.6)
    draw = ImageDraw.Draw(card)
    unit = min(w, h)
    blocks = [(title, frames._font(round(unit * 0.075)), 1.0), (subtitle, frames._font(round(unit * 0.04)), 0.85),
              (small, frames._font(round(unit * 0.024)), 0.7)]
    laid = []
    for text, font, alpha in blocks:
        if text:
            for line in _wrap(draw, text, font, int(w * 0.84)):
                box = draw.textbbox((0, 0), line or " ", font=font)
                laid.append((line, font, alpha, box[3] - box[1]))
            laid.append(("", font, alpha, round(unit * 0.03)))  # gap after each block
    total = sum(x[3] * 1.25 for x in laid)
    y = (h - total) / 2
    rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
    for line, font, alpha, lh in laid:
        if line:
            tw = draw.textlength(line, font=font)
            fill = tuple(round(c * alpha + int(background[1 + 2 * k:3 + 2 * k], 16) * (1 - alpha)) for k, c in enumerate(rgb))
            draw.text(((w - tw) / 2, y), line, font=font, fill=fill)
        y += lh * 1.25
    target = out_path(out, "end_card.mp4")
    with tempfile.TemporaryDirectory(prefix="vtk-card-") as tmp:
        png = Path(tmp) / "card.png"
        card.save(png)
        ffmpeg.run(["-loop", "1", "-framerate", "30", "-i", str(png), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", "-n", str(target)])
    return target
