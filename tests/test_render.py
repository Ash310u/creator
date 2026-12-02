import hashlib

import pytest

from videotoolkit import media, recipe, render, timeline
from videotoolkit.jobs import JobManager
from videotoolkit.project import Project
from videotoolkit.recipe import Change


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_render_cut_keeps_sync_and_source(workdir):
    source = workdir / "raw" / "take1.mp4"
    before = sha(source)
    p = Project.create(["raw/take1.mp4"])
    recipe.apply(p, [Change(action="add", op="remove_silence", params={"threshold_db": -40})], based_on=1)
    recipe.apply(p, [Change(action="add", op="cut", params={"ranges": [[4.0, 4.5]], "snap_to_words": False})], based_on=2)
    expected = timeline.compile_version(p).duration

    result = render.render(p, "preview", encoder="cpu")
    assert abs(result.duration - expected) < 0.06
    assert result.warnings == []
    assert (result.width, result.height) == (640, 360)  # never upscaled
    assert sha(source) == before  # original footage untouched

    # Rendering again never overwrites the first file.
    again = render.render(p, "preview", encoder="cpu")
    assert again.path != result.path


def test_render_older_version_and_many_cuts(workdir):
    p = Project.create(["raw/take1.mp4"])
    ranges = [[t, t + 0.1] for t in [0.3, 0.7, 1.1, 1.5, 4.0, 4.4, 4.8, 5.2]]
    recipe.apply(p, [Change(action="add", op="cut", params={"ranges": ranges, "snap_to_words": False})], based_on=1)
    result = render.render(p, "preview", encoder="cpu")
    assert abs(result.duration - timeline.compile_version(p).duration) < 0.06
    assert result.warnings == []

    first = render.render(p, "preview", version=1, encoder="cpu")
    assert abs(first.duration - 6.0) < 0.06


def test_render_as_job_reports_progress(workdir):
    p = Project.create(["raw/take1.mp4"])
    jobs = JobManager()
    job = jobs.start("render", "preview", lambda j: render.render(p, "preview", encoder="cpu", progress=j.report))
    assert jobs.wait(job, 60)
    assert job.status == "done", job.error
    assert job.result.duration > 5.9


@pytest.mark.parametrize("name", list(render.PRESETS))
def test_canvas_sizes_are_even_and_fit(workdir, name):
    p = Project.create(["raw/take1.mp4"])
    preset = render.PRESETS[name]
    w, h = render.canvas_size(p, preset)
    assert w % 2 == 0 and h % 2 == 0
    if preset.aspect == "source":
        assert w <= 640 and h <= 360  # never upscaled
    else:
        assert (w, h) == preset.size  # platform shapes have a fixed size
