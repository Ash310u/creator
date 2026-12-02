import pytest

from videotoolkit.project import Project, ProjectError, Step


def test_create_open_and_versions(workdir):
    p = Project.create(["raw/take1.mp4"])
    assert p.root == workdir / "raw" / "take1_edit"
    assert list(p.data.sources) == ["A"]
    assert p.data.current_version == 1

    v2 = p.commit([Step(id=p.new_step_id(), op="trim", params={"source": "A", "start": 1})], "trim", based_on=1)
    assert v2.version == 2

    again = Project.open(str(p.root))
    assert again.load_version().steps[0].op == "trim"

    # Restoring is itself a new version, so it can be undone too.
    v3 = again.restore(1)
    assert v3.version == 3 and v3.steps == []
    assert [v.version for v in again.versions()] == [1, 2, 3]


def test_stale_edit_is_rejected(workdir):
    p = Project.create(["raw/take1.mp4"])
    p.commit([], "a", based_on=1)
    with pytest.raises(ProjectError, match="latest is 2"):
        p.commit([], "b", based_on=1)


def test_existing_project_is_not_overwritten(workdir):
    Project.create(["raw/take1.mp4"])
    with pytest.raises(ProjectError, match="already exists"):
        Project.create(["raw/take1.mp4"])


def test_changed_source_is_detected(workdir):
    p = Project.create(["raw/take1.mp4"])
    assert p.changed_sources() == []
    with open(workdir / "raw" / "take1.mp4", "ab") as fh:
        fh.write(b"x")
    assert p.changed_sources() == ["A"]
