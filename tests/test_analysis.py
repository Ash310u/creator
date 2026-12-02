import os

import pytest

from conftest import MEDIA, make_two_shot_clip
from videotoolkit import analysis
from videotoolkit.project import Project


def test_silences_found_and_cached(workdir):
    p = Project.create(["raw/take1.mp4"])
    ranges = analysis.silences(p, "A", threshold_db=-40, min_silence=0.5)
    assert len(ranges) == 1
    start, end = ranges[0]
    assert abs(start - 2.0) < 0.1 and abs(end - 3.5) < 0.1
    assert analysis.has_cached(p, "A", "silences", {"threshold_db": -40, "min_silence": 0.5})
    # A different setting is a different cache entry.
    assert analysis.silences(p, "A", threshold_db=-40, min_silence=2.0) == []


def test_loudness(workdir):
    p = Project.create(["raw/take1.mp4"])
    loud = analysis.loudness(p, "A")
    assert -40 < loud["integrated_lufs"] < 0
    assert loud["true_peak_db"] <= 0.5


def test_shots_detects_hard_cut(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "two.mp4"
    clip.write_bytes(make_two_shot_clip(MEDIA / "two_shots.mp4").read_bytes())
    p = Project.create([str(clip)])
    shots = analysis.shots(p, "A")
    assert len(shots) == 2
    assert abs(shots[0][1] - 3.0) < 0.1


@pytest.mark.slow
def test_transcript_has_word_timings(speech_workdir):
    p = Project.create(["raw/talk.mp4"])
    t = analysis.transcript(p, "A", model=os.environ.get("VTK_TEST_MODEL", "base"))
    text = " ".join(s["text"] for s in t["segments"]).lower()
    assert "welcome" in text and "watching" in text
    words = analysis.words(p, "A")
    assert all(w[1] <= w[2] for w in words)
    # "Thanks" comes after the two-second pause.
    thanks = next(w for w in words if w[0].lower().startswith("thanks"))
    welcome = next(w for w in words if w[0].lower().startswith("welcome"))
    assert thanks[1] - welcome[2] > 1.5
