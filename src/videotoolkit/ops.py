"""Edit operations: their settings, ranges, defaults and presets.

Every operation the recipe can contain is registered here. The same
definitions validate edits and answer `list_options`, so Claude always sees
exactly what the code accepts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class OpError(ValueError):
    pass


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- cutting ------------------------------------------------------------------


class TrimParams(Params):
    source: str = Field("A", description="Source id, e.g. 'A'.")
    start: float = Field(0.0, ge=0, description="Keep from this time (seconds, source time).")
    end: float | None = Field(None, gt=0, description="Keep until this time (seconds). Empty = until the end.")

    @model_validator(mode="after")
    def _order(self):
        if self.end is not None and self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class CutParams(Params):
    source: str = Field("A", description="Source id.")
    ranges: list[tuple[float, float]] = Field(
        ..., min_length=1, description="Ranges to remove, as [start, end] pairs in source seconds."
    )
    snap_to_words: bool = Field(
        True,
        description="Move cut edges to word boundaries so no kept word is clipped. "
        "A word more than half inside a range is removed whole. Needs a transcript.",
    )
    reason: str = Field("", max_length=200, description="Why this was cut, e.g. 'retake' or 'filler'.")

    @model_validator(mode="after")
    def _ranges(self):
        for a, b in self.ranges:
            if a < 0 or b <= a:
                raise ValueError(f"bad range [{a}, {b}]: need 0 <= start < end")
        return self


class RemoveSilenceParams(Params):
    source: str = Field("all", description="Source id, or 'all'.")
    threshold_db: float = Field(-35.0, ge=-80, le=-10, description="Quieter than this counts as silence (dBFS).")
    min_silence: float = Field(0.6, ge=0.1, le=10, description="Only remove pauses at least this long (seconds).")
    padding: float = Field(0.15, ge=0, le=1, description="Silence kept on each side of a removed pause (seconds).")


class SequenceParams(Params):
    order: list[str] = Field(..., min_length=1, description="Source ids in playback order, e.g. ['B', 'A'].")


# ---- registry -------------------------------------------------------------------


@dataclass(frozen=True)
class Op:
    name: str
    category: str
    summary: str
    params: type[Params]
    presets: dict[str, dict[str, Any]] = field(default_factory=dict)


REGISTRY: dict[str, Op] = {
    op.name: op
    for op in [
        Op("trim", "cut", "Keep only part of a source.", TrimParams),
        Op("cut", "cut", "Remove time ranges from a source (retakes, mistakes, filler).", CutParams),
        Op(
            "remove_silence", "cut", "Remove pauses automatically.", RemoveSilenceParams,
            presets={
                "gentle": {"min_silence": 1.0, "padding": 0.25},
                "natural": {"min_silence": 0.6, "padding": 0.15},
                "tight": {"min_silence": 0.4, "padding": 0.08},
                "jumpcut": {"min_silence": 0.25, "padding": 0.04},
            },
        ),
        Op("sequence", "arrange", "Set the playback order of sources (default: the order they were added).", SequenceParams),
    ]
}


def get(name: str) -> Op:
    try:
        return REGISTRY[name]
    except KeyError:
        raise OpError(f"Unknown operation '{name}'. Available: {', '.join(REGISTRY)}") from None


def validate(name: str, params: dict[str, Any]) -> dict[str, Any]:
    """Check settings for an operation and return them with defaults filled in.

    A "preset" key applies that preset's values; explicit values win over it.
    """
    op = get(name)
    params = dict(params)
    preset = params.pop("preset", None)
    if preset is not None:
        if preset not in op.presets:
            raise OpError(f"'{name}' has no preset '{preset}'. Presets: {', '.join(op.presets) or 'none'}")
        params = {**op.presets[preset], **params}
    try:
        model = op.params.model_validate(params)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or name}: {e['msg']}" for e in exc.errors())
        raise OpError(f"Invalid settings for '{name}': {problems}") from None
    return model.model_dump()


# ---- describing options -------------------------------------------------------------


def _type_text(schema: dict[str, Any]) -> str:
    if "anyOf" in schema:
        return " or ".join(_type_text(s) for s in schema["anyOf"] if s.get("type") != "null") + " (optional)"
    if "enum" in schema:
        return "one of " + ", ".join(map(str, schema["enum"]))
    t = schema.get("type", "any")
    if t == "array":
        items = schema.get("items") or {}
        if "prefixItems" in items or "prefixItems" in schema:
            return "list of [start, end] pairs, e.g. [[12.5, 14.0], [30.2, 31.0]]"
        return f"list of {_type_text(items)}" if items else "list"
    return {"number": "number", "integer": "integer", "string": "text", "boolean": "true/false"}.get(t, t)


def describe(name: str) -> str:
    op = get(name)
    schema = op.params.model_json_schema()
    required = set(schema.get("required", []))
    lines = [f"{op.name} ({op.category}): {op.summary}"]
    for key, prop in schema["properties"].items():
        bits = [_type_text(prop)]
        lo = prop.get("minimum", prop.get("exclusiveMinimum"))
        hi = prop.get("maximum", prop.get("exclusiveMaximum"))
        if lo is not None or hi is not None:
            bits.append(f"range {lo if lo is not None else '…'} to {hi if hi is not None else '…'}")
        bits.append("required" if key in required else f"default {prop.get('default')!r}")
        lines.append(f"  - {key}: {', '.join(bits)}. {prop.get('description', '')}".rstrip())
    if op.presets:
        lines.append("  presets: " + "; ".join(f"{k} = {v}" for k, v in op.presets.items()))
    return "\n".join(lines)


def overview() -> str:
    by_cat: dict[str, list[Op]] = {}
    for op in REGISTRY.values():
        by_cat.setdefault(op.category, []).append(op)
    lines = ["Operations (use list_options with a name for settings):"]
    for cat, items in by_cat.items():
        lines.append(f"[{cat}]")
        lines += [f"  {op.name}: {op.summary}" + (f" Presets: {', '.join(op.presets)}." if op.presets else "") for op in items]
    return "\n".join(lines)


Action = Literal["add", "update", "remove", "enable", "disable"]
