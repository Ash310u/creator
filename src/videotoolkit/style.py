"""Style packs: a whole look (pacing, colour, captions, music, fades, loudness) applied in one step.

Built-in packs cover common formats. Users can save the look of any project as
their own pack and apply it to other projects. Steps added by a pack are
tagged with the group 'style', so applying another pack replaces them.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import ops, recipe
from .project import Project, ProjectError, Step, Version

GROUP = "style"
# Operations that describe a look rather than this video's content.
STYLE_OPS = ("remove_silence", "color", "captions", "reframe", "fade", "loudness", "music", "clean_audio", "transition")

BUILTIN: dict[str, dict[str, Any]] = {
    "documentary": {
        "summary": "Calm narration-led look: gentle pause removal, cinematic grade, clean two-line subtitles, "
                   "music low under the voice, slow fades, -14 LUFS.",
        "steps": {
            "remove_silence": {"preset": "gentle"},
            "color": {"preset": "cinematic", "intensity": 0.7},
            "captions": {"preset": "clean"},
            "fade": {"fade_in": 0.8, "fade_out": 1.5},
            "loudness": {"preset": "youtube"},
            "music": {"volume_db": -24, "duck_db": 12, "fade_in": 2, "fade_out": 3},
        },
    },
    "shorts_bold": {
        "summary": "Vertical short: natural pause removal, big karaoke captions, punchy colour, face-following crop, "
                   "upbeat music, -14 LUFS.",
        "steps": {
            "remove_silence": {"preset": "natural"},
            "captions": {"preset": "karaoke"},
            "color": {"preset": "vibrant", "intensity": 0.5},
            "reframe": {"mode": "face"},
            "fade": {"fade_in": 0.2, "fade_out": 0.6},
            "loudness": {"preset": "youtube"},
            "music": {"preset": "upbeat", "volume_db": -20},
        },
    },
    "podcast_clip": {
        "summary": "Podcast or interview clip: tight pauses, bold yellow captions, face-following crop, light noise "
                   "reduction, -14 LUFS, no music.",
        "steps": {
            "remove_silence": {"preset": "tight"},
            "captions": {"preset": "bold_yellow"},
            "reframe": {"mode": "face", "smoothing": 0.85},
            "clean_audio": {"preset": "light"},
            "loudness": {"preset": "youtube"},
        },
    },
    "ugc_ad": {
        "summary": "UGC-style ad: jump cuts, boxed captions, bright colour, face-following crop, music bed.",
        "steps": {
            "remove_silence": {"preset": "jumpcut"},
            "captions": {"preset": "boxed"},
            "color": {"preset": "vibrant", "intensity": 0.4},
            "reframe": {"mode": "face"},
            "loudness": {"preset": "youtube"},
            "music": {"preset": "upbeat", "volume_db": -22},
        },
    },
    "clean": {
        "summary": "Neutral: minimal captions, natural colour, short fades, -14 LUFS.",
        "steps": {
            "captions": {"preset": "minimal"},
            "color": {"preset": "neutral"},
            "fade": {"fade_in": 0.3, "fade_out": 0.5},
            "loudness": {"preset": "youtube"},
        },
    },
}


def styles_dir() -> Path:
    d = Path(os.environ.get("VTK_STYLES") or Path.home() / ".config" / "videotoolkit" / "styles")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,60}", name):
        raise ProjectError("Style names may use letters, digits, '-' and '_' (up to 60).")
    return name


def load(name: str) -> dict[str, Any]:
    if name in BUILTIN:
        return BUILTIN[name]
    f = styles_dir() / f"{_safe_name(name)}.json"
    if not f.exists():
        raise ProjectError(f"No style '{name}'. Styles: {', '.join(list_names())}")
    return json.loads(f.read_text())


def list_names() -> list[str]:
    return list(BUILTIN) + sorted(f.stem for f in styles_dir().glob("*.json"))


def describe_all() -> str:
    lines = ["Built-in styles:"]
    lines += [f"  {k}: {v['summary']}" for k, v in BUILTIN.items()]
    saved = sorted(styles_dir().glob("*.json"))
    if saved:
        lines.append("Saved styles:")
        for f in saved:
            data = json.loads(f.read_text())
            lines.append(f"  {f.stem}: {data.get('summary') or ', '.join(data['steps'])}")
    return "\n".join(lines)


def _same_slot(step: Step, op_name: str, params: dict[str, Any]) -> bool:
    keys = ops.get(op_name).unique_by
    return step.op == op_name and keys is not None and all(step.params.get(k) == params.get(k) for k in keys)


def style_steps(project: Project, steps: list[Step], name: str, music: str | None = None,
                overrides: dict[str, dict[str, Any]] | None = None) -> tuple[list[Step], list[str]]:
    """Return `steps` with the style applied, and a log. Doesn't save anything."""
    pack = load(name)
    overrides = overrides or {}
    if bad := [k for k in overrides if k not in STYLE_OPS]:
        raise ProjectError(f"Overrides can only change {', '.join(STYLE_OPS)}; not {', '.join(bad)}.")
    out = [s for s in steps if s.group != GROUP]
    log: list[str] = []
    wanted = {**{k: dict(v) for k, v in pack["steps"].items()}}
    for k, v in overrides.items():
        wanted[k] = {**wanted.get(k, {}), **v}
    for op_name, params in wanted.items():
        params = dict(params)
        if op_name == "music":
            path = params.pop("path", None) or music
            if not path:
                log.append("music skipped (no music file given)")
                continue
            params["path"] = path
        params = ops.validate(op_name, params)
        recipe._check_refs(project, params)
        existing = next((s for s in out if _same_slot(s, op_name, params)), None)
        if existing:
            existing.params = params
            existing.group = GROUP
            log.append(f"{op_name} updated ({existing.id})")
        else:
            out.append(Step(id=project.new_step_id(), op=op_name, params=params, group=GROUP))
            log.append(f"{op_name} added")
    return out, log


def apply(project: Project, name: str, music: str | None = None, overrides: dict[str, dict[str, Any]] | None = None,
          based_on: int | None = None) -> tuple[Version, list[str]]:
    current = project.load_version()
    steps = [s.model_copy(deep=True) for s in current.steps]
    steps, log = style_steps(project, steps, name, music, overrides)
    version = project.commit(steps, f"Style '{name}'", based_on if based_on is not None else current.version)
    return version, log


def save(project: Project, name: str, summary: str = "", version: int | None = None) -> Path:
    """Save the look of a project version (its style operations) as a reusable style."""
    if name in BUILTIN:
        raise ProjectError(f"'{name}' is a built-in style; choose another name.")
    ver = project.load_version(version)
    steps: dict[str, dict[str, Any]] = {}
    for s in ver.steps:
        if not s.enabled or s.op not in STYLE_OPS:
            continue
        params = dict(s.params)
        if s.op == "music":
            params.pop("path", None)  # the look, not this project's file
        if s.op in ("remove_silence", "clean_audio"):
            params["source"] = "all"
        if s.op == "transition" and params.get("where") == "times":
            continue  # tied to this video's timing
        steps[s.op] = params
    if not steps:
        raise ProjectError("This version has no style steps to save (colour, captions, music, pacing, fades, loudness...).")
    f = styles_dir() / f"{_safe_name(name)}.json"
    f.write_text(json.dumps({"summary": summary, "steps": steps}, indent=2))
    return f
