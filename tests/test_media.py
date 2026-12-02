import pytest

from videotoolkit import media, paths


def test_inspect_reads_basic_fields(clip):
    info = media.inspect(clip)
    assert info.has_video and info.has_audio
    assert (info.width, info.height) == (640, 360)
    assert info.fps == "30/1"
    assert abs(info.duration - 6.0) < 0.1
    assert "640x360" in info.summary()


def test_paths_outside_roots_are_refused(workdir):
    assert paths.resolve("raw/take1.mp4", must_exist=True).name == "take1.mp4"
    with pytest.raises(paths.PathNotAllowed):
        paths.resolve("/etc/passwd")
    with pytest.raises(paths.PathNotAllowed):
        paths.resolve("../outside.mp4")


def test_symlink_escape_is_refused(workdir):
    (workdir / "link").symlink_to("/etc")
    with pytest.raises(paths.PathNotAllowed):
        paths.resolve("link/passwd")
