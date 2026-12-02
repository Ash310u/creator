from PIL import Image

from conftest import MEDIA, make_two_shot_clip
from videotoolkit import frames
from videotoolkit.project import Project


def test_overview_one_per_shot_plus_interval():
    picks = frames.overview_times([[0, 10], [10, 100]], interval=30)
    assert [p.label for p in picks] == ["shot 1", "shot 2.1", "shot 2.2", "shot 2.3"]
    assert picks[0].time == 5
    assert all(10 < p.time < 100 for p in picks[1:])


def test_contact_sheet_for_two_shots(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "two.mp4"
    clip.write_bytes(make_two_shot_clip(MEDIA / "two_shots.mp4").read_bytes())
    p = Project.create([str(clip)])
    sheets, picks = frames.frames(p, "A", mode="overview")
    assert len(picks) == 2 and len(sheets) == 1
    with Image.open(sheets[0]) as im:
        assert im.width == 4 * 320 + 6  # four tiles across

    sheets, picks = frames.frames(p, "A", mode="around", center=3.0, window=0.5, per_second=8)
    assert len(picks) == 8


def test_max_frames_thins_evenly(workdir):
    p = Project.create(["raw/take1.mp4"])
    sheets, picks = frames.frames(p, "A", mode="around", center=3, window=3, per_second=30, max_frames=20)
    assert len(picks) == 20 and len(sheets) == 2
    assert picks[-1].time > 5  # the end is still covered
