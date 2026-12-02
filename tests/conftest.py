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
