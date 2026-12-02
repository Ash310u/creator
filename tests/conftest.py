import os
import subprocess
from pathlib import Path

import pytest

MEDIA = Path(__file__).parent / ".media"


def make_clip(path: Path, *, duration=6.0, fps="30", size="640x360", silence=(2.0, 3.5)) -> Path:
    """Test clip: moving test pattern plus a 440 Hz tone that is muted during `silence`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        a, b = silence
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc2=s={size}:r={fps}:d={duration}",
             "-f", "lavfi", "-i", f"sine=f=440:sample_rate=48000:d={duration}",
             "-af", f"volume=enable='between(t,{a},{b})':volume=0",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(path)],
            check=True,
        )
    return path


@pytest.fixture(scope="session")
def clip() -> Path:
    return make_clip(MEDIA / "tone_6s.mp4")


@pytest.fixture()
def workdir(tmp_path, clip, monkeypatch):
    """A temporary approved folder containing a copy of the test clip."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VTK_ROOTS", raising=False)
    target = tmp_path / "raw" / "take1.mp4"
    target.parent.mkdir()
    target.write_bytes(clip.read_bytes())
    return tmp_path


def make_two_shot_clip(path: Path) -> Path:
    """3 s of test pattern, then a hard cut to 3 s of colour bars."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3",
             "-f", "lavfi", "-i", "smptehdbars=s=640x360:r=30:d=3",
             "-f", "lavfi", "-i", "sine=f=330:sample_rate=48000:d=6",
             "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
             "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
            check=True,
        )
    return path


SPEECH = "Hello and welcome to the channel. Today we test the editor. Thanks for watching."


def make_speech_clip(path: Path) -> Path:
    """Synthesised speech with a two-second pause in the middle, over a test pattern."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        part1, part2 = path.with_suffix(".p1.wav"), path.with_suffix(".p2.wav")
        subprocess.run(["espeak-ng", "-s", "150", "-w", str(part1), "Hello and welcome to the channel. Today we test the editor."], check=True)
        subprocess.run(["espeak-ng", "-s", "150", "-w", str(part2), "Thanks for watching."], check=True)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(part1), "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono:d=2", "-i", str(part2),
             "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30",
             "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
             "-map", "3:v", "-map", "[a]", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", str(path)],
            check=True,
        )
        part1.unlink()
        part2.unlink()
    return path


@pytest.fixture()
def speech_workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src = make_speech_clip(MEDIA / "speech.mp4")
    target = tmp_path / "raw" / "talk.mp4"
    target.parent.mkdir()
    target.write_bytes(src.read_bytes())
    return tmp_path


ASTRONAUT_URL = "https://raw.githubusercontent.com/scikit-image/scikit-image/v0.22.0/skimage/data/astronaut.png"


def make_moving_face_clip(path: Path) -> Path:
    """A real face (public-domain NASA portrait from scikit-image) sliding left to right on a wide frame."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        face = MEDIA / "astronaut.png"
        if not face.exists():
            import urllib.request

            urllib.request.urlretrieve(ASTRONAUT_URL, face)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=c=0x303030:s=1280x720:r=30:d=6",
             "-loop", "1", "-i", str(face),
             "-f", "lavfi", "-i", "sine=f=440:sample_rate=48000:d=6",
             "-filter_complex", "[1:v]scale=360:360[f];[0:v][f]overlay=x='60+t*(1280-360-120)/6':y=180:shortest=1[v]",
             "-map", "[v]", "-map", "2:a", "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
            check=True,
        )
    return path
