"""create_asset: narration, music bed and end card."""

import wave
from pathlib import Path

import numpy as np
import pytest

from videotoolkit import assets, media

KOKORO = Path.home() / ".cache" / "videotoolkit" / "kokoro" / "kokoro-v1.0.onnx"


def test_script_paragraphs_skip_markers_and_notes():
    text = "# note\n[title: X] [image: a] Hello there. How are you?\nFine.\n\n[chapter: 2] Second part."
    assert assets.script_paragraphs(text) == [["Hello there.", "How are you?", "Fine."], ["Second part."]]


def test_music_bed_is_stereo_quiet_at_edges_and_never_overwrites(workdir):
    a = assets.music_bed(12, "uplifting")
    b = assets.music_bed(12, "uplifting")
    assert a != b and a.parent.name == "assets"
    with wave.open(str(a)) as w:
        assert w.getnchannels() == 2 and abs(w.getnframes() / w.getframerate() - 12) < 0.01
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2).astype(float) / 32767
    sr = 48000
    assert np.abs(x[: sr // 10]).max() < 0.05  # fades in
    assert np.abs(x[5 * sr: 6 * sr]).max() > 0.2  # audible in the middle
    with pytest.raises(Exception, match="mood"):
        assets.music_bed(10, "jazzy")


def test_end_card_is_a_silent_video(workdir):
    out = assets.end_card("Thanks for watching", "Made with video-toolkit", "Images: NASA (public domain)",
                          duration=3, size=(640, 360))
    info = media.inspect(out)
    assert info.has_video and info.has_audio and abs(info.duration - 3) < 0.1
    assert info.display_size == (640, 360)


@pytest.mark.slow
@pytest.mark.skipif(not KOKORO.exists(), reason="Kokoro voice model not downloaded")
def test_narrate_makes_speech_video(workdir):
    out, secs = assets.narrate("Hello there. This is a test.\n\nSecond paragraph.", size=(640, 360))
    info = media.inspect(out)
    assert out.suffix == ".mp4" and info.has_audio and 2 < secs < 12
    assert abs(info.duration - secs) < 0.2
