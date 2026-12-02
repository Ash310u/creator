import re

import opentimelineio as otio
import pytest
from PIL import Image

from conftest import MEDIA, make_moving_face_clip
from videotoolkit import check, export, recipe, render, server, thumbs
from videotoolkit.project import Project
from videotoolkit.recipe import Change

MODEL = "base"


def add(p, op, **params):
    v, _ = recipe.apply(p, [Change(action="add", op=op, params=params)], based_on=p.data.current_version)
    return v


def test_check_finds_flash_and_unsafe_captions(workdir):
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[1.0, 2.0], [2.2, 4.0]], snap_to_words=False)  # leaves a 0.2 s shot
    add(p, "captions", margin=0.02)
    text = check.run(p, preset="shorts")
    assert "Very short shot (0.20s)" in text
    assert "keep at least 24%" in text
    assert "No transcript" in text


def test_check_render_passes_clean_output(workdir):
    p = Project.create(["raw/take1.mp4"])
    out = render.render(p, "preview", encoder="cpu").path
    text = check.run(p, render_path=out)
    assert text.startswith("PASS"), text
    assert "LUFS" in text


@pytest.mark.slow
def test_check_finds_clipped_word(speech_workdir):
    p = Project.create(["raw/talk.mp4"])
    from videotoolkit import analysis

    analysis.transcript(p, "A", model=MODEL)
    welcome = next(w for w in analysis.words(p, "A") if w[0].lower().startswith("welcome"))
    mid = (welcome[1] + welcome[2]) / 2
    add(p, "cut", ranges=[[mid, 2.0]], snap_to_words=False)
    assert "clips the word 'welcome'" in check.run(p)
    # With snapping, the same sloppy cut is clean.
    add(p, "cut", ranges=[[0.0, 0.01]], snap_to_words=True)  # unrelated step to make a new version
    p2 = Project.create(["raw/talk.mp4"], project_dir="snapped_edit")
    analysis.transcript(p2, "A", model=MODEL)
    add(p2, "cut", ranges=[[mid, 2.0]], snap_to_words=True)
    assert "clips the word" not in check.run(p2)


def test_thumbnail_suggest_and_export_crops_to_face(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "face.mp4"
    clip.write_bytes(make_moving_face_clip(MEDIA / "moving_face.mp4").read_bytes())
    p = Project.create([str(clip)])
    sheets, text = thumbs.suggest(p, "A", count=4, interval=1.0)
    assert sheets and "face" in text
    assert re.search(r"face (0\.[1-9]|1\.0)", text)  # at least one candidate shows a face

    out, note = thumbs.export(p, 5.0, "A", aspect="9:16", text="Big news\nToday")
    assert "enlarged" in note  # 720p source -> 1080x1920
    with Image.open(out) as im:
        assert im.size == (1080, 1920)
    import numpy as np

    from videotoolkit import faces

    with Image.open(out) as im:
        bgr = np.array(im.convert("RGB"))[..., ::-1].copy()
    found = faces.detect_in_frame(bgr)
    assert found
    x, _, w, _, _ = max(found, key=lambda f: f[2] * f[3])
    assert 0.25 < (x + w / 2) / 1080 < 0.75


@pytest.mark.parametrize("fmt", list(export.FORMATS))
def test_export_timeline_round_trips(workdir, fmt):
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[1.0, 2.0], [3.0, 3.5]], snap_to_words=False)
    add(p, "color", preset="warm")
    text = export.export(p, fmt)
    path = re.search(r": (/\S+)", text).group(1)
    adapter = export.FORMATS[fmt][0]
    read = otio.adapters.read_from_file(path, adapter_name=adapter)
    timeline = read if isinstance(read, otio.schema.Timeline) else next(read.find_children(descended_from_type=otio.schema.Timeline))
    video = [t for t in timeline.tracks if t.kind == otio.schema.TrackKind.Video][0]
    clips = list(video.find_clips())
    assert len(clips) == 3
    assert abs(timeline.duration().to_seconds() - 4.5) < 0.1
    assert "colour grade" in text  # reported as not included


def test_server_tools_registered():
    names = {t.name for t in server._server._tool_manager.list_tools()}
    assert {"check", "thumbnail", "export_timeline"} <= names


def test_thumbnail_suggestions_are_varied(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "two.mp4"
    from conftest import make_two_shot_clip

    clip.write_bytes(make_two_shot_clip(MEDIA / "two_shots.mp4").read_bytes())
    p = Project.create([str(clip)])
    _, text = thumbs.suggest(p, "A", count=4, interval=0.5)
    times = [float(x) for x in re.findall(r"\((\d+\.\d+)s\)", text)]
    assert len(times) == 2  # one per distinct shot, not four near-identical frames
    assert min(times) < 3.0 < max(times)
