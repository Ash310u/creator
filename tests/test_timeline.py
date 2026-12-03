import pytest

from videotoolkit import ops, recipe, timeline
from videotoolkit.project import Project, ProjectError
from videotoolkit.recipe import Change


def add(p, op, **params):
    v, _ = recipe.apply(p, [Change(action="add", op=op, params=params)], based_on=p.data.current_version)
    return v


def test_no_steps_plays_everything(workdir):
    p = Project.create(["raw/take1.mp4"])
    tl = timeline.compile_version(p)
    assert len(tl.segments) == 1 and abs(tl.duration - 6.0) < 0.05


def test_trim_and_cut_on_frame_grid(workdir):
    p = Project.create(["raw/take1.mp4"])
    add(p, "trim", source="A", start=0.5, end=5.5)
    add(p, "cut", source="A", ranges=[[1.01, 2.0]], snap_to_words=False)
    tl = timeline.compile_version(p)
    assert [(s.start, s.end) for s in tl.segments] == [(0.5, 1.0), (2.0, 5.5)]
    for s in tl.segments:  # every edge is a whole frame at 30 fps
        assert abs(s.start * 30 - round(s.start * 30)) < 1e-6
        assert abs(s.end * 30 - round(s.end * 30)) < 1e-6


def test_remove_silence_with_preset_and_tweak(workdir):
    p = Project.create(["raw/take1.mp4"])
    v = add(p, "remove_silence", preset="natural", threshold_db=-40)
    tl = timeline.compile_version(p)
    assert len(tl.segments) == 2
    assert abs(tl.duration - (6.0 - (1.5 - 2 * 0.15))) < 0.1

    # Tweak one number: more padding keeps more of the pause.
    step_id = v.steps[0].id
    recipe.apply(p, [Change(action="update", step_id=step_id, params={"padding": 0.5})], based_on=v.version)
    assert timeline.compile_version(p).duration > tl.duration + 0.5

    # Undo by restoring the earlier version.
    p.restore(v.version)
    assert abs(timeline.compile_version(p).duration - tl.duration) < 1e-6


def test_snap_to_words():
    words = [["Hello", 0.0, 0.4], ["um", 0.5, 0.7], ["world", 0.8, 1.2]]
    # A sloppy cut around "um" that clips the edges of both neighbours.
    assert timeline.snap_to_words(0.35, 0.85, words) == (0.4, 0.8)
    # A cut covering most of "world" removes all of it.
    assert timeline.snap_to_words(0.9, 1.3, words) == (0.8, 1.3)


def test_validation_errors_are_readable(workdir):
    p = Project.create(["raw/take1.mp4"])
    with pytest.raises(ops.OpError, match="min_silence"):
        add(p, "remove_silence", min_silence=50)
    with pytest.raises(ops.OpError, match="no preset"):
        add(p, "remove_silence", preset="extreme")
    with pytest.raises(ProjectError, match="Unknown source"):
        add(p, "trim", source="Z", start=1)
    with pytest.raises(ops.OpError, match="Unknown operation"):
        add(p, "explode")


def test_list_options_text():
    text = ops.describe("remove_silence")
    assert "min_silence" in text and "range 0.1 to 10" in text and "default 0.6" in text
    assert "jumpcut" in text
    assert "remove_silence" in ops.overview()


def test_cut_accepts_start_and_end(workdir):
    p = Project.create(["raw/take1.mp4"])
    v = add(p, "cut", start=1.0, end=2.0, snap_to_words=False)
    assert v.steps[0].params["ranges"] == [(1.0, 2.0)] or v.steps[0].params["ranges"] == [[1.0, 2.0]]
    assert abs(timeline.compile_version(p).duration - 5.0) < 0.05


def test_remove_silence_never_cuts_into_words(workdir, monkeypatch):
    p = Project.create(["raw/take1.mp4"])
    # Pretend a soft word starts inside the detected silence (2.0-3.5 s).
    monkeypatch.setattr(timeline.analysis, "words", lambda project, sid: [["soft", 3.2, 3.6], ["word", 1.5, 1.9]])
    add(p, "remove_silence", threshold_db=-40, padding=0.0)
    tl = timeline.compile_version(p)
    kept = [(s.start, s.end) for s in tl.segments]
    assert any(a < 3.2 and b >= 3.6 for a, b in kept), kept  # the soft word survives whole


def test_kept_span_keeps_a_word_whose_first_instant_was_cut(workdir):
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[1.0, 2.02]], snap_to_words=False)  # kept part starts on the frame at 2.033
    tl = timeline.compile_version(p)
    span = tl.kept_span("A", 2.02, 2.5)  # a word starting 13 ms before the kept part
    assert span is not None and abs(span[0] - 1.0) < 0.05
    assert tl.kept_span("A", 1.2, 1.6) is None  # a word inside the cut


def test_update_with_preset_and_clean_cut_params(workdir):
    p = Project.create(["raw/take1.mp4"])
    v = add(p, "captions", preset="clean")
    v, _ = recipe.apply(p, [Change(action="update", step_id=v.steps[0].id, params={"preset": "bold_yellow", "uppercase": False})],
                        based_on=v.version)
    caps = v.steps[0].params
    assert caps["color"] == "#FFE500" and caps["words_per_line"] == 3 and caps["uppercase"] is False
    v = add(p, "cut", start=1.0, end=2.0, snap_to_words=False)
    assert "start" not in v.steps[-1].params and "end" not in v.steps[-1].params


def test_render_file_accepts_bare_name(workdir):
    from videotoolkit import render

    p = Project.create(["raw/take1.mp4"])
    out = render.render(p, "preview", encoder="cpu")
    import os

    assert p.render_file(os.path.basename(out.path)) == __import__("pathlib").Path(out.path)
    with pytest.raises(ProjectError):
        p.render_file("../../raw/take1.mp4")


def test_remove_silence_keeps_a_silent_clip_whole(workdir):
    import subprocess

    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3", "-c:v", "libx264", "-c:a", "aac",
                    str(workdir / "raw" / "card.mp4")], check=True)
    p = Project.create(["raw/take1.mp4", "raw/card.mp4"])
    add(p, "remove_silence", threshold_db=-40)
    tl = timeline.compile_version(p)
    card = [s for s in tl.segments if s.source == "B"]
    assert len(card) == 1 and card[0].duration > 2.9  # the end card survives
    assert sum(s.duration for s in tl.segments if s.source == "A") < 5.5  # the pause in A is still removed
