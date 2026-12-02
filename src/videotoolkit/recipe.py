"""Apply a batch of changes to the recipe and save it as a new version."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from . import ops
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
            _check_sources(project, params)
            step = Step(id=project.new_step_id(), op=ch.op, params=params)
            pos = len(steps) if ch.position is None else max(0, min(ch.position, len(steps)))
            steps.insert(pos, step)
            log.append(f"added {step.id} {ch.op}")
        elif ch.action == "update":
            step = find(ch.step_id)
            merged = {**step.params, **(ch.params or {})}
            step.params = ops.validate(step.op, merged)
            _check_sources(project, step.params)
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


def _check_sources(project: Project, params: dict[str, Any]) -> None:
    sid = params.get("source")
    if sid and sid != "all":
        project.source(sid)
    for sid in params.get("order", []) or []:
        project.source(sid)


def describe_version(version: Version) -> str:
    lines = [f"Version {version.version} (based on {version.based_on}): {version.note}"]
    if not version.steps:
        lines.append("  (no steps: plays all sources in full)")
    for s in version.steps:
        flag = "" if s.enabled else " [disabled]"
        params = ", ".join(f"{k}={_short(v)}" for k, v in s.params.items())
        lines.append(f"  {s.id} {s.op}{flag}: {params}")
    return "\n".join(lines)


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + "..."
