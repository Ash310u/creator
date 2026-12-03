"""build_from_script and style packs."""

import pytest
from PIL import Image

from test_effects import add
from videotoolkit import script, style, timeline
from videotoolkit.project import Project, ProjectError

WORDS = [["Stephen", 0.2, 0.5], ["Hawkins", 0.5, 0.9], ["was", 0.9, 1.0], ["born", 1.0, 1.3], ["in", 1.3, 1.4],
         ["Oxford.", 1.4, 1.9], ["At", 3.6, 3.7], ["21", 3.7, 4.0], ["-year", 4.0, 4.2], ["-old", 4.2, 4.4],
         ["he", 4.4, 4.5], ["was", 4.5, 4.6], ["told", 4.6, 5.0]]
SCRIPT = """# opening
[title: Stephen Hawking] [image: photo] Stephen Hawking was born in Oxford.
[chapter: 1963] [image: photo2] At 21-year-old he was told
"""


@pytest.fixture()
def scripted(workdir, monkeypatch, tmp_path):
    monkeypatch.setattr(script.analysis, "words", lambda project, sid: WORDS)
    monkeypatch.setattr(timeline.analysis, "words", lambda project, sid: WORDS)
    monkeypatch.setenv("VTK_STYLES", str(tmp_path / "styles"))
    (workdir / "assets").mkdir()
    for name in ("photo", "photo2"):
        Image.new("RGB", (320, 180), (200, 50, 50)).save(workdir / "assets" / f"{name}.jpg")
    return Project.create(["raw/take1.mp4"])


def test_parse_markers_and_skip_notes():
    tokens, markers = script.parse(SCRIPT)
    assert tokens[:2] == ["Stephen", "Hawking"]
    assert [(m.kind, m.value, m.token) for m in markers] == [
        ("title", "Stephen Hawking", 0), ("image", "photo", 0), ("chapter", "1963", 6), ("image", "photo2", 6)]
    with pytest.raises(ProjectError, match="unknown marker"):
        script.parse("[picture: x] hello")


def test_markers_land_on_their_words(scripted):
    p = scripted
    version, text = script.apply(p, SCRIPT, assets_dir="assets")
    steps = {s.op: [] for s in version.steps}
    for s in version.steps:
        steps[s.op].append(s.params)
    b1, b2 = steps["broll"]
    assert b1["at"] == 0.2 and b1["until"] == 3.6 and b1["fade"] == 0.5  # until the next visual
    assert b2["at"] == 3.6 and b2["until"] == pytest.approx(5.6)  # until just after the last word
    chapter = next(t for t in steps["text"] if t["text"] == "1963")
    assert chapter["at"] == 3.6
    assert "misheard" in text and "'Hawkins'->'Hawking'" in text
    assert all(s.group == "script" for s in version.steps)


def test_rebuilding_replaces_script_steps_and_keeps_others(scripted):
    p = scripted
    add(p, "color", preset="warm")
    script.apply(p, SCRIPT, assets_dir="assets")
    v, _ = script.apply(p, SCRIPT.replace("[chapter: 1963] ", ""), assets_dir="assets")
    assert sum(1 for s in v.steps if s.op == "broll") == 2
    assert not any(s.params.get("text") == "1963" for s in v.steps)
    assert any(s.op == "color" and s.group is None for s in v.steps)


def test_style_with_script_fixes_captions(scripted):
    p = scripted
    v, text = script.apply(p, SCRIPT, assets_dir="assets", style_name="documentary")
    caps = next(s for s in v.steps if s.op == "captions")
    assert ["Hawkins", "Hawking"] in [list(x) for x in caps.params["replace"]]
    assert "music skipped" in text  # no music file given


def test_style_replaces_previous_style_and_updates_single_steps(scripted):
    p = scripted
    add(p, "captions", preset="minimal")  # the user's own captions step
    v, _ = style.apply(p, "podcast_clip")
    v, log = style.apply(p, "documentary")
    caps = [s for s in v.steps if s.op == "captions"]
    assert len(caps) == 1 and caps[0].params["lines"] == 2  # 'clean' preset
    assert not any(s.op == "clean_audio" for s in v.steps)  # podcast_clip's step was replaced
    assert any(s.op == "remove_silence" and s.params["min_silence"] == 1.0 for s in v.steps)


def test_save_and_reuse_a_style(scripted, workdir):
    p = scripted
    style.apply(p, "shorts_bold", overrides={"captions": {"color": "#00FF00"}})
    style.save(p, "my_brand", summary="green captions")
    assert "my_brand: green captions" in style.describe_all()
    q = Project.create(["raw/take1.mp4"], project_dir=str(workdir / "other_edit"))
    v, _ = style.apply(q, "my_brand")
    assert next(s for s in v.steps if s.op == "captions").params["color"] == "#00FF00"
    with pytest.raises(ProjectError, match="built-in"):
        style.save(p, "documentary")
