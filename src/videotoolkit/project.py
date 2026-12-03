"""Projects, the edit recipe and its version history.

A project is a folder next to the footage:

    <name>_edit/
      project.json        sources and the current version number
      versions/v0001.json one file per recipe version (never rewritten)
      cache/              analysis results (transcripts, silences, scenes...)
      renders/            rendered videos
      frames/             contact sheets and frames for Claude to look at

Source footage is only ever read. Each edit writes a new version file, so
any earlier version can be restored.
"""

from __future__ import annotations

import json
import os
import string
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from . import media, paths


class ProjectError(ValueError):
    pass


class Source(BaseModel):
    id: str
    path: str
    fingerprint: str
    info: media.MediaInfo


class Step(BaseModel):
    id: str
    op: str
    params: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    group: str | None = None  # set by tools that add many steps at once (e.g. 'script', 'style'), so they can be replaced together


class Version(BaseModel):
    version: int
    based_on: int
    created: str
    note: str = ""
    steps: list[Step] = Field(default_factory=list)


class ProjectFile(BaseModel):
    name: str
    created: str
    sources: dict[str, Source]
    current_version: int = 1
    next_step: int = 1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _fingerprint(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _write_json(path: Path, data: BaseModel) -> None:
    """Write atomically so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w") as fh:
        fh.write(data.model_dump_json(indent=2))
    os.replace(tmp, path)


def _source_ids():
    for letter in string.ascii_uppercase:
        yield letter
    n = 1
    while True:
        yield f"S{n}"
        n += 1


class Project:
    def __init__(self, root: Path, data: ProjectFile):
        self.root = root
        self.data = data

    # ---- opening -----------------------------------------------------------

    @classmethod
    def create(cls, media_paths: list[str], project_dir: str | None = None, name: str | None = None) -> Project:
        if not media_paths:
            raise ProjectError("Give at least one media file.")
        files = [paths.resolve(p, must_exist=True) for p in media_paths]
        for f in files:
            if not f.is_file():
                raise ProjectError(f"{f} is not a file")
        name = name or files[0].stem
        root = paths.resolve(project_dir) if project_dir else files[0].parent / f"{name}_edit"
        if (root / "project.json").exists():
            raise ProjectError(f"A project already exists at {root}. Open it instead.")

        sources: dict[str, Source] = {}
        for sid, f in zip(_source_ids(), files, strict=False):
            info = media.inspect(f)
            if not info.has_video and not info.has_audio:
                raise ProjectError(f"{f} has no audio or video streams")
            sources[sid] = Source(id=sid, path=str(f), fingerprint=_fingerprint(f), info=info)

        data = ProjectFile(name=name, created=_now(), sources=sources)
        project = cls(root, data)
        for sub in ("versions", "cache", "renders", "frames"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        _write_json(root / "versions" / "v0001.json", Version(version=1, based_on=0, created=_now(), note="Project created"))
        project.save()
        return project

    @classmethod
    def open(cls, path: str) -> Project:
        root = paths.resolve(path, must_exist=True)
        if root.is_file() and root.name == "project.json":
            root = root.parent
        if not (root / "project.json").exists():
            raise ProjectError(f"No project found at {root} (missing project.json).")
        data = ProjectFile.model_validate_json((root / "project.json").read_text())
        return cls(root, data)

    def save(self) -> None:
        _write_json(self.root / "project.json", self.data)

    def add_sources(self, media_paths: list[str]) -> list[str]:
        """Add footage to an existing project. Returns the new source ids."""
        added = []
        ids = _source_ids()
        for f in (paths.resolve(p, must_exist=True) for p in media_paths):
            if not f.is_file():
                raise ProjectError(f"{f} is not a file")
            if any(s.path == str(f) for s in self.data.sources.values()):
                raise ProjectError(f"{f.name} is already in the project.")
            info = media.inspect(f)
            if not info.has_video and not info.has_audio:
                raise ProjectError(f"{f} has no audio or video streams")
            sid = next(i for i in ids if i not in self.data.sources)
            self.data.sources[sid] = Source(id=sid, path=str(f), fingerprint=_fingerprint(f), info=info)
            added.append(sid)
        self.save()
        return added

    # ---- sources -----------------------------------------------------------

    def source(self, sid: str) -> Source:
        try:
            return self.data.sources[sid]
        except KeyError:
            known = ", ".join(self.data.sources)
            raise ProjectError(f"Unknown source '{sid}'. Sources: {known}") from None

    def changed_sources(self) -> list[str]:
        """Sources whose file was modified or removed since the project was created."""
        changed = []
        for sid, src in self.data.sources.items():
            p = Path(src.path)
            if not p.exists() or _fingerprint(p) != src.fingerprint:
                changed.append(sid)
        return changed

    # ---- versions ----------------------------------------------------------

    def version_path(self, n: int) -> Path:
        return self.root / "versions" / f"v{n:04d}.json"

    def load_version(self, n: int | None = None) -> Version:
        n = self.data.current_version if n is None else n
        p = self.version_path(n)
        if not p.exists():
            raise ProjectError(f"Version {n} does not exist. Latest is {self.data.current_version}.")
        return Version.model_validate_json(p.read_text())

    def versions(self) -> list[Version]:
        files = sorted((self.root / "versions").glob("v*.json"))
        return [Version.model_validate_json(f.read_text()) for f in files]

    def new_step_id(self) -> str:
        sid = f"s{self.data.next_step}"
        self.data.next_step += 1
        return sid

    def commit(self, steps: list[Step], note: str, based_on: int) -> Version:
        """Save `steps` as a new version. Refuses if `based_on` is not the latest."""
        latest = self.data.current_version
        if based_on != latest:
            raise ProjectError(
                f"Edit was based on version {based_on}, but the latest is {latest}. "
                "Read the current recipe and try again."
            )
        version = Version(version=latest + 1, based_on=based_on, created=_now(), note=note, steps=steps)
        _write_json(self.version_path(version.version), version)
        self.data.current_version = version.version
        self.save()
        return version

    def restore(self, n: int) -> Version:
        old = self.load_version(n)
        return self.commit([s.model_copy(deep=True) for s in old.steps], f"Restored version {n}", self.data.current_version)

    # ---- folders -----------------------------------------------------------

    def cache_dir(self, sid: str) -> Path:
        d = self.root / "cache" / sid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def renders_dir(self) -> Path:
        d = self.root / "renders"
        d.mkdir(exist_ok=True)
        return d

    def render_file(self, name: str) -> Path:
        """A rendered file of this project, given as a full path or just its file name."""
        path = Path(name)
        if not path.is_absolute():
            path = self.renders_dir() / path.name if not path.exists() else path
        path = path.resolve()
        if not path.is_relative_to(self.renders_dir().resolve()) or not path.is_file():
            raise ProjectError(f"'{name}' is not a file in this project's renders folder ({self.renders_dir()}).")
        return path

    def frames_dir(self) -> Path:
        d = self.root / "frames"
        d.mkdir(exist_ok=True)
        return d


def read_json(path: Path) -> Any:
    return json.loads(path.read_text())
