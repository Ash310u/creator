import numpy as np
import pytest

from conftest import MEDIA, make_moving_face_clip
from test_effects import grab
from videotoolkit import faces, recipe, render
from videotoolkit.project import Project
from videotoolkit.recipe import Change


@pytest.mark.slow
def test_vertical_crop_follows_the_face(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "face.mp4"
    clip.write_bytes(make_moving_face_clip(MEDIA / "moving_face.mp4").read_bytes())
    p = Project.create([str(clip)])

    track = faces.track(p, "A")
    assert len(track) >= 8  # a face in (nearly) every sample
    xs = [x for _, x, _, _ in track]
    assert xs[-1] - xs[0] > 0.4  # it moves from left to right

    recipe.apply(p, [Change(action="add", op="reframe", params={"mode": "face", "smoothing": 0.5})], based_on=1)
    out = render.render(p, "preview_vertical", encoder="cpu").path
    for t in (1.0, 3.0, 5.0):
        frame = grab(out, t).astype(np.uint8)[..., ::-1].copy()  # RGB -> BGR for OpenCV
        found = faces.detect_in_frame(frame)
        assert found, f"no face visible in the vertical crop at {t}s"
        x, _, w, _, _ = max(found, key=lambda f: f[2] * f[3])
        centre = (x + w / 2) / frame.shape[1]
        assert 0.2 < centre < 0.8, f"face off-centre at {t}s: {centre:.2f}"
