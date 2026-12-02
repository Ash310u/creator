"""End-to-end through the MCP tool functions, on a clip with real (synthesised) speech."""

import os
import re

import pytest

from videotoolkit import server
from videotoolkit.recipe import Change

MODEL = os.environ.get("VTK_TEST_MODEL", "base")


@pytest.mark.slow
def test_cut_by_transcript_render_and_undo(speech_workdir):
    out = server.project_open(media=["raw/talk.mp4"])
    project = re.search(r": (/\S+_edit)", out).group(1)

    summary = server.analyze(project, transcribe_model=MODEL, wait_seconds=50)
    assert "transcript:" in summary and "shots: 1" in summary

    hit = server.search(project, kind="text", query="Today we test")
    start = float(hit.splitlines()[1].split("-")[0])
    sentence = server.search(project, kind="text", query="editor")
    end = float(sentence.splitlines()[1].split(":")[0].split("-")[1])

    # Cut the middle sentence, slightly sloppily; word snapping fixes the edges.
    result = server.edit(project, [Change(action="add", op="cut", params={"ranges": [[start + 0.05, end - 0.05]], "reason": "test"})],
                         based_on_version=1)
    assert "Saved version 2" in result

    text = server.render(project, preset="preview", wait_seconds=50)
    assert "Rendered version 2" in text and "Warnings" not in text

    sheets = server.frames(project, mode="overview")
    assert sheets[0].startswith("1 frame(s)")

    rendered = re.search(r": (/\S+\.mp4)", text).group(1)
    review = server.frames(project, mode="overview", render=rendered)
    assert len(review) >= 2

    undo = server.history(project, restore=1)
    assert "new version 3" in undo
    recipe_text = server.get_recipe(project, show_segments=True)
    assert "no steps" in recipe_text


def test_list_options_and_errors(workdir):
    assert "remove_silence" in server.list_options()
    assert "youtube_1080p" in server.list_options()
    assert "padding" in server.list_options("remove_silence")
    with pytest.raises(Exception, match="outside the approved folders"):
        server.project_open(media=["/etc/hostname"])


def test_silence_search(workdir):
    out = server.project_open(media=["raw/take1.mp4"])
    project = re.search(r": (/\S+_edit)", out).group(1)
    res = server.search(project, kind="silences", min_length=1.0, threshold_db=-40)
    assert "1 of 1" in res
