"""Apply a batch of changes to the recipe and save it as a new version."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from . import media, ops, paths
from .project import Project, ProjectError, Step, Version


class Change(BaseModel):
    """One change to the recipe.

    - add:     op + params (optionally position, 0-based)
    - update:  step_id + params to change (merged into the existing settings)
    - remove / enable / disable: step_id
    """

    model_config = ConfigDict(extra="forbid")
    action: ops.Action
    op: str | None = None
    params: dict[str, Any] | None = None
    step_id: str | None = None
    position: int | None = None


def apply(project: Project, changes: list[Change], based_on: int, note: str = "") -> tuple[Version, list[str]]:
    if not changes:
        raise ProjectError("No changes given.")
    current = project.load_version()
    steps = [s.model_copy(deep=True) for s in current.steps]
    log: list[str] = []

    def find(step_id: str | None) -> Step:
        for s in steps:
            if s.id == step_id:
                return s
        raise ProjectError(f"No step '{step_id}' in version {current.version}. Steps: {', '.join(s.id for s in steps) or 'none'}")

    for ch in changes:
        if ch.action == "add":
            if not ch.op:
                raise ProjectError("'add' needs an op.")
            params = ops.validate(ch.op, ch.params or {})
            _check_refs(project, params)
            _check_unique(steps, ch.op, params)
            step = Step(id=project.new_step_id(), op=ch.op, params=params)
            pos = len(steps) if ch.position is None else max(0, min(ch.position, len(steps)))
            steps.insert(pos, step)
            log.append(f"added {step.id} {ch.op}")
        elif ch.action == "update":
            step = find(ch.step_id)
            changes_ = dict(ch.params or {})
            preset = changes_.pop("preset", None)
            base = dict(step.params)
            if preset is not None:  # a preset replaces the values it defines; explicit values still win
                op = ops.get(step.op)
                if preset not in op.presets:
                    raise ops.OpError(f"'{step.op}' has no preset '{preset}'. Presets: {', '.join(op.presets) or 'none'}")
                base.update(op.presets[preset])
            step.params = ops.validate(step.op, {**base, **changes_})
            _check_refs(project, step.params)
            _check_unique([x for x in steps if x is not step], step.op, step.params)
            log.append(f"updated {step.id} {step.op}: " + ", ".join(f"{k}={v}" for k, v in (ch.params or {}).items()))
        elif ch.action == "remove":
            step = find(ch.step_id)
            steps.remove(step)
            log.append(f"removed {step.id} {step.op}")
        else:
            step = find(ch.step_id)
            step.enabled = ch.action == "enable"
            log.append(f"{ch.action}d {step.id} {step.op}")

    version = project.commit(steps, note or "; ".join(log), based_on)
    return version, log


FILE_KEYS = ("path", "lut")


def _check_refs(project: Project, params: dict[str, Any]) -> None:
    """Sources must exist; files (music, images, B-roll, LUTs) must exist inside approved folders."""
    sid = params.get("source")
    if sid and sid != "all":
        project.source(sid)
    for sid in params.get("order", []) or []:
        project.source(sid)
    for key in FILE_KEYS:
        if params.get(key):
            resolved = paths.resolve(params[key], must_exist=True)
            if not resolved.is_file():
                raise ProjectError(f"{key}: {resolved} is not a file")
            params[key] = str(resolved)
            if key == "path":
                info = media.inspect(resolved)  # fails clearly if FFmpeg can't read it
                if not (info.has_video or info.has_audio):
                    raise ProjectError(f"{resolved} has no audio or video")


def _check_unique(others: list[Step], op_name: str, params: dict[str, Any]) -> None:
    keys = ops.get(op_name).unique_by
    if keys is None:
        return
    for other in others:
        if other.op == op_name and all(other.params.get(k) == params.get(k) for k in keys):
            where = f" for {', '.join(f'{k}={params.get(k)}' for k in keys)}" if keys else ""
            raise ProjectError(
                f"The recipe already has a '{op_name}' step{where} ({other.id}). Update it instead of adding another."
            )


PAGE = 40


def describe_version(version: Version, op: str | None = None, page: int = 1) -> str:
    lines = [f"Version {version.version} (based on {version.based_on}): {version.note}"]
    if not version.steps:
        lines.append("  (no steps: plays all sources in full)")
    steps = [s for s in version.steps if op is None or s.op == op]
    pages = max(1, -(-len(steps) // PAGE))
    page = min(max(1, page), pages)
    if pages > 1:
        lines.append(f"  {len(steps)} step(s), page {page} of {pages}" + (f"; call again with page={page + 1} for more" if page < pages else ""))
    for s in steps[(page - 1) * PAGE: page * PAGE]:
        flag = ("" if s.enabled else " [disabled]") + (f" [{s.group}]" if s.group else "")
        params = ", ".join(f"{k}={_short(v)}" for k, v in s.params.items())
        lines.append(f"  {s.id} {s.op}{flag}: {params}")
    return "\n".join(lines)


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + "..."
