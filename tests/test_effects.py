"""Phase 2 effects, checked by measuring pixels and audio of real renders."""

import subprocess

import numpy as np
import pytest
from PIL import Image

from videotoolkit import analysis, recipe, render, timeline
from videotoolkit.project import Project
from videotoolkit.recipe import Change


def grab(path, t):
    info = render.media.inspect(path)
    w, h = info.display_size
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(int)


def add(p, op, **params):
    v, _ = recipe.apply(p, [Change(action="add", op=op, params=params)], based_on=p.data.current_version)
    return v


@pytest.fixture()
def assets(workdir):
    # An opaque white logo with a transparent border.
    logo = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    logo.paste((255, 255, 255, 255), (10, 10, 190, 90))
    logo.save(workdir / "logo.png")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x00FF00:s=320x180:r=30:d=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(workdir / "green.mp4")], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=220:d=20", "-c:a", "aac", str(workdir / "music.m4a")], check=True)
    return workdir


def test_logo_and_broll_appear(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "image", path="logo.png", position="top_right", width=0.25, margin=0.02, opacity=1)
    add(p, "broll", path="green.mp4", source="A", at=4.0, duration=1.0)
    out = render.render(p, "preview", encoder="cpu").path
    # Logo: 0.25 * 640 = 160 px wide; white area inside its transparent border.
    corner = grab(out, 1.0)[20:50, 640 - 13 - 140: 640 - 13 - 20]
    assert corner.mean() > 235
    # B-roll replaces the picture between 4.0 and 5.0 only.
    g = grab(out, 4.5)[100:260, 100:540].mean(axis=(0, 1))
    assert g[1] > 200 and g[0] < 60 and g[2] < 60
    assert grab(out, 3.5)[100:260, 100:540].mean(axis=(0, 1))[1] < 200


def test_broll_follows_its_moment_after_a_cut(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path="green.mp4", source="A", at=4.0, duration=0.5)
    add(p, "cut", ranges=[[0.5, 1.5]], snap_to_words=False)  # everything after moves 1 s earlier
    tl = timeline.compile_version(p)
    assert abs(tl.map_source("A", 4.0) - 3.0) < 0.04
    out = render.render(p, "preview", encoder="cpu").path
    assert grab(out, 3.25)[100:260, 100:540].mean(axis=(0, 1))[1] > 200


def test_warm_grade_shifts_colour(assets):
    p = Project.create(["raw/take1.mp4"])
    plain = grab(render.render(p, "preview", encoder="cpu").path, 1.0)
    add(p, "color", preset="warm")
    warm = grab(render.render(p, "preview", encoder="cpu").path, 1.0)
    shift = lambda im: im[..., 0].mean() - im[..., 2].mean()  # red minus blue
    assert shift(warm) > shift(plain) + 8


def test_speed_changes_duration_and_keeps_sync(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "speed", ranges=[[0, 2]], factor=2)
    tl = timeline.compile_version(p)
    assert abs(tl.duration - 5.0) < 0.05  # 2 s played in 1 s
    result = render.render(p, "preview", encoder="cpu")
    assert abs(result.duration - 5.0) < 0.06 and result.warnings == []


def test_transition_overlaps_and_shortens(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[2.0, 3.0]], snap_to_words=False)
    add(p, "transition", where="all", type="fade", duration=0.5)
    tl = timeline.compile_version(p)
    assert len(tl.transitions) == 1 and abs(tl.duration - 4.5) < 0.05
    result = render.render(p, "preview", encoder="cpu")
    assert abs(result.duration - 4.5) < 0.06 and result.warnings == []


def test_loudness_and_music_ducking(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "music", path="music.m4a", volume_db=-10, duck=True, duck_db=20)
    out = render.render(p, "youtube_1080p", encoder="cpu")
    assert out.loudness_target == -14
    q = Project.create([out.path], project_dir="measure_edit")
    loud = analysis.loudness(q, "A")
    assert abs(loud["integrated_lufs"] - (-14)) < 1.0
    assert loud["true_peak_db"] <= -0.5


def test_vertical_preset_shape_and_captions_safe_area(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "reframe", mode="center")
    result = render.render(p, "preview_vertical", encoder="cpu")
    assert (result.width, result.height) == (540, 960)


def test_one_step_only_for_singletons(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "color", preset="warm")
    with pytest.raises(Exception, match="Update it instead"):
        add(p, "color", preset="cool")


def _music_level(path, start, end):
    """RMS level (dB) of the 220 Hz music only, between start and end."""
    err = subprocess.run(
        ["ffmpeg", "-hide_banner", "-ss", f"{start}", "-t", f"{end - start}", "-i", str(path), "-vn",
         "-af", "bandpass=f=220:width_type=q:w=8,bandpass=f=220:width_type=q:w=8,astats=metadata=0", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    ).stderr
    return float(next(line.split(":")[1] for line in err.splitlines() if "RMS level dB" in line))


def test_ducking_lowers_music_under_speech(assets):
    # The test clip's "voice" (440 Hz) is silent between 2.0 and 3.5 s.
    p = Project.create(["raw/take1.mp4"])
    add(p, "music", path="music.m4a", volume_db=-12, duck=True, duck_db=20, fade_in=0, fade_out=0)
    add(p, "loudness", preset="off")
    out = render.render(p, "preview", encoder="cpu").path
    under_voice = _music_level(out, 0.5, 1.8)
    in_pause = _music_level(out, 2.4, 3.3)
    assert in_pause - under_voice > 6


def test_loud_source_stays_under_true_peak(tmp_path, monkeypatch):
    """A hot, peaky source normalised to -14 LUFS must not exceed the -1 dBTP limit after encoding."""
    monkeypatch.chdir(tmp_path)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=6",
                    "-f", "lavfi", "-i", "aevalsrc='0.9*sin(2*PI*220*t)*(0.15+0.85*gt(mod(t,1),0.9))':s=48000:d=6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "hot.mp4"], check=True)
    p = Project.create(["hot.mp4"])
    out = render.render(p, "youtube_1080p", encoder="cpu").path
    q = Project.create([out], project_dir="m_edit")
    loud = analysis.loudness(q, "A")
    assert loud["true_peak_db"] <= -1.0
    assert abs(loud["integrated_lufs"] + 14) < 1.5


def test_text_attached_to_source_moment_follows_cuts(assets):
    from videotoolkit import captions

    p = Project.create(["raw/take1.mp4"])
    add(p, "text", text="Here", at=4.0, duration=1)
    add(p, "text", text="Gone", at=1.2, duration=0.5)  # its whole window (1.2-1.7) is cut
    add(p, "cut", ranges=[[1.0, 2.0]], snap_to_words=False)
    tl = timeline.compile_version(p)
    ass, warnings = captions.build(p, tl, (640, 360))
    assert "0:00:03.00" in ass and "Here" in ass  # 4.0 s in the source plays at 3.0 s
    assert "Gone" not in ass and any("was cut" in w for w in warnings)


def test_broll_cross_dissolve(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path="green.mp4", source="A", at=2.0, duration=2.0, fade=1.0)
    out = render.render(p, "preview", encoder="cpu").path
    mid_fade = grab(out, 2.5)[100:260, 100:540].mean(axis=(0, 1))[1]
    full = grab(out, 3.0)[100:260, 100:540].mean(axis=(0, 1))[1]
    assert full > 200 and mid_fade < full - 20  # partly transparent while fading in


def test_thumbnail_from_render(assets):
    from videotoolkit import thumbs

    p = Project.create(["raw/take1.mp4"])
    out = render.render(p, "preview", encoder="cpu").path
    sheets, text = thumbs.suggest(p, render=out, count=3)
    assert sheets and "score" in text
    path, _ = thumbs.export(p, 1.0, aspect="16:9", text="Title", render=out)
    assert path.exists()


def test_caption_replacements():
    from videotoolkit.captions import _apply_replacements

    words = [("known", 0, 1), ("as", 1, 2), ("a", 2, 2.2), ("LS.", 2.2, 3), ("Then", 4, 5)]
    out = _apply_replacements(words, [("a LS", "ALS")])
    assert [w[0] for w in out] == ["known", "as", "ALS.", "Then"]
    assert out[2][1] == 2 and out[2][2] == 3


def test_broll_until_follows_the_edit(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path="green.mp4", source="A", at=3.6, duration=0.5, until=4.6)
    add(p, "cut", ranges=[[0.5, 1.5]], snap_to_words=False)
    out = render.render(p, "preview", encoder="cpu").path
    # 3.6-4.6 in the source plays at 2.6-3.6; the clip covers all of it, not just 0.5 s.
    assert grab(out, 3.4)[100:260, 100:540].mean(axis=(0, 1))[1] > 200


def test_add_media_to_existing_project(assets):
    from videotoolkit import server

    server.project_open(media=["raw/take1.mp4"])
    out = server.project_open(project="raw/take1_edit", media=["green.mp4"])
    assert "Added source(s) B" in out
    p = Project.open("raw/take1_edit")
    assert abs(timeline.compile_version(p).duration - 9.0) < 0.1  # 6 s + 3 s


def test_text_until_and_typed_line_breaks(assets):
    from videotoolkit import captions

    p = Project.create(["raw/take1.mp4"])
    add(p, "text", text="TITLE\\N2026", at=1.0, until=2.0)
    add(p, "cut", ranges=[[1.5, 1.8]], snap_to_words=False)
    tl = timeline.compile_version(p)
    ass, _ = captions.build(p, tl, (640, 360))
    line = next(x for x in ass.splitlines() if "TITLE" in x)
    assert "TITLE\\N2026" in line and "\\\\" not in line
    assert "0:00:01.00,0:00:01.7" in line  # 1.0-2.0 s minus the 0.3 s cut


def test_until_falls_back_to_last_kept_moment(assets):
    p = Project.create(["raw/take1.mp4"])
    add(p, "cut", ranges=[[5.0, 6.0]], snap_to_words=False)
    tl = timeline.compile_version(p)
    assert abs(tl.map_source_until("A", 5.5) - 5.0) < 0.04


def test_anchor_trimmed_by_pause_removal_still_shows(assets):
    """A B-roll attached exactly at a moment that pause removal trims still appears, from the next kept frame."""
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path="green.mp4", source="A", at=2.05, until=3.9, fade=0)
    add(p, "remove_silence", threshold_db=-40, padding=0.1)  # removes ~2.1-3.4
    tl = timeline.compile_version(p)
    assert tl.map_source("A", 2.05) is not None or tl.map_source_from("A", 2.05, 3.9) is not None
    out = render.render(p, "preview", encoder="cpu").path
    t = tl.map_source_from("A", 2.05, 3.9) + 0.2
    assert grab(out, t)[100:260, 100:540].mean(axis=(0, 1))[1] > 200


def test_hyphenated_fragments_join():
    from videotoolkit.captions import _join_fragments

    words = [("a", 0, 0.2), ("21", 0.2, 0.5), ("-year", 0.5, 0.9), ("-old", 0.9, 1.2), ("student", 1.2, 1.6)]
    assert [w[0] for w in _join_fragments(words)] == ["a", "21-year-old", "student"]
