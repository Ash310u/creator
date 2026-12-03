"""review (render + check + one contact sheet in one step), project_status and paged recipes."""

from PIL import Image

from test_effects import add, assets  # noqa: F401  (fixture)
from videotoolkit import recipe, review, status, timeline
from videotoolkit.project import Project


def test_review_passes_and_renders_finals(assets):  # noqa: F811
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path="green.mp4", source="A", at=1.0, duration=1.5)
    add(p, "text", text="Hello", start=3.0, duration=1.5)
    res = review.run(p, "preview", final_presets=["youtube_1080p"], encoder="cpu")
    assert "PASS" in res.text, res.text
    assert "Final 'youtube_1080p'" in res.text and "OK" in res.text
    assert len(res.images) == 1
    with Image.open(res.images[0]) as im:
        assert im.width > 600


def test_review_shows_problems_first_and_skips_finals(workdir, monkeypatch):
    words = [["one", 0.5, 1.0], ["two", 1.2, 1.9], ["three", 4.0, 4.6]]
    monkeypatch.setattr(timeline.analysis, "words", lambda project, sid: words)
    monkeypatch.setattr(review.check.analysis, "words", lambda project, sid: words)
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[1.5, 3.0]], snap_to_words=False)  # clips 'two'
    res = review.run(p, "preview", final_presets=["youtube_1080p"], encoder="cpu")
    assert "PROBLEMS" in res.text and "clips the word 'two'" in res.text
    assert "skipped because of the problems" in res.text
    picks = review._picks(timeline.compile_version(p), 4.5, review.check.check_edit(p))
    assert picks[0].label == "PROBLEM" and abs(picks[0].time - 1.5) < 0.05


def test_project_status_and_paged_recipe(workdir):
    p = Project.create(["raw/take1.mp4"])
    assert "no steps yet" in status.summary(p) and "Next:" in status.summary(p)
    for i in range(45):
        add(p, "text", text=f"t{i}", start=i * 0.1, duration=0.5)
    text = status.summary(p)
    assert "45x text" in text and "not rendered yet" in text
    page1 = recipe.describe_version(p.load_version())
    assert "page 1 of 2" in page1 and "t39" in page1 and "t40" not in page1
    assert "t44" in recipe.describe_version(p.load_version(), page=2)
    assert "t3" in recipe.describe_version(p.load_version(), op="text", page=1)


def test_dark_end_card_is_a_note_not_a_problem(workdir):
    import subprocess

    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3", "-c:v", "libx264", "-c:a", "aac",
                    str(workdir / "raw" / "card.mp4")], check=True)
    p = Project.create(["raw/take1.mp4", "raw/card.mp4"])
    add(p, "remove_silence", threshold_db=-40)
    res = review.run(p, "preview", encoder="cpu")
    assert "PASS" in res.text and "silent clip B" in res.text, res.text
