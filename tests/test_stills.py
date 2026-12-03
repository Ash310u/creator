"""Still images as B-roll get a smooth pan-and-zoom, aimed at the face."""

import numpy as np
from PIL import Image

from conftest import MEDIA, make_moving_face_clip
from test_effects import add, grab
from videotoolkit import render, stills
from videotoolkit.project import Project


def _photo(workdir):
    make_moving_face_clip(MEDIA / "moving_face.mp4")  # makes sure the astronaut photo is downloaded
    # A wide photo with the face on the right, so a centred crop would miss it.
    face = Image.open(MEDIA / "astronaut.png").convert("RGB").resize((400, 400))
    photo = Image.new("RGB", (1600, 900), (40, 40, 40))
    photo.paste(face, (1100, 250))
    photo.save(workdir / "photo.jpg")
    return workdir / "photo.jpg"


def test_image_broll_moves_and_finds_the_face(workdir):
    photo = _photo(workdir)
    p = Project.create(["raw/take1.mp4"])
    add(p, "broll", path=str(photo), source="A", at=1.0, duration=3.0, motion="zoom_in", motion_amount=0.3)
    out = render.render(p, "preview", encoder="cpu").path
    first, last = grab(out, 1.1), grab(out, 3.9)
    assert np.abs(first - last).mean() > 3  # the picture moves
    # The zoom is aimed at the face on the right, which stays in frame: the right third shows it,
    # the left third is the plain grey background.
    w = first.shape[1]
    assert last[:, 2 * w // 3:].mean() > last[:, : w // 3].mean() + 30


def test_auto_motion_alternates_and_clips_are_cached(workdir):
    photo = _photo(workdir)
    assert {stills.resolve_move("auto", f"img{i}.jpg") for i in range(8)} == {"zoom_in", "zoom_out"}
    p = Project.create(["raw/take1.mp4"])
    a = stills.make_clip(p, str(photo), (320, 180), 1.0, 30.0, "pan_left", 0.2)
    b = stills.make_clip(p, str(photo), (320, 180), 1.0, 30.0, "pan_left", 0.2)
    assert a == b and a.exists()
    assert render.media.inspect(a).duration > 0.9


def test_thumbnail_from_a_still_image_source(workdir):
    from videotoolkit import thumbs

    photo = _photo(workdir)
    p = Project.create([str(photo)], project_dir=str(workdir / "thumb_edit"))
    out, _ = thumbs.export(p, 0, "A", "16:9", "Big title\\nsecond line")
    with Image.open(out) as im:
        assert im.size == (1280, 720)
