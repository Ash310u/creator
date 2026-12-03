"""Review an edit in one step: render a preview, check it, and show only what needs attention.

Replaces the render -> get_job -> check -> frames cycle. The reply lists the
problems found and comes with one contact sheet: the problem moments first,
then frames spread over the whole video, so the edit can be judged at a glance.
If nothing is wrong and final presets are given, those are rendered too.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import check, frames, media, render, timeline
from .project import Project, ProjectError

SHEET_FRAMES = 16
MAX_PROBLEM_FRAMES = 8


@dataclass
class ReviewResult:
    text: str
    images: list[Path] = field(default_factory=list)

    def summary(self) -> str:
        return self.text


def _picks(tl: timeline.Timeline, duration: float, problems: list[check.Finding]) -> list[frames.Pick]:
    picks = [frames.Pick(round(f.time, 3), "PROBLEM") for f in problems if f.time is not None][:MAX_PROBLEM_FRAMES]
    # Fill the rest with the moments where the picture changes most: B-roll and title starts,
    # then evenly spaced frames.
    marks: list[float] = []
    for b in tl.effects.get("broll", []):
        window = b["until"] if b.get("until") is not None else b["at"] + b["duration"]
        if (t := tl.map_source_from(b["source"], b["at"], window)) is not None:
            marks.append(t + 0.8)
    for t in tl.effects.get("text", []):
        if t.get("at") is not None:
            window = t["until"] if t.get("until") is not None else t["at"] + t["duration"]
            if (o := tl.map_source_from(t["source"], t["at"], window)) is not None:
                marks.append(o + 0.6)
        else:
            marks.append(t["start"] + 0.6)
    room = SHEET_FRAMES - len(picks)
    even = [duration * (i + 0.5) / room for i in range(room)] if room > 0 else []
    chosen = sorted({round(m, 2) for m in marks if 0 <= m < duration})
    if len(chosen) > room:  # thin out evenly
        step = len(chosen) / room
        chosen = [chosen[int(i * step)] for i in range(room)]
    else:  # top up with evenly spaced frames away from the chosen ones
        for t in even:
            if len(chosen) >= room:
                break
            if all(abs(t - c) > duration / (room * 2) for c in chosen):
                chosen.append(round(t, 2))
    return picks + [frames.Pick(t, "") for t in sorted(chosen)]


def run(project: Project, preset: str = "preview", version: int | None = None, final_presets: list[str] | None = None,
        check_as: str | None = None, encoder: str = "auto", progress: Callable[[float], None] | None = None) -> ReviewResult:
    final_presets = final_presets or []
    for name in [preset, *final_presets, *([check_as] if check_as else [])]:
        if name not in render.PRESETS:
            raise ProjectError(f"Unknown preset '{name}'. Presets: {', '.join(render.PRESETS)}")
    target = check_as or (final_presets[0] if final_presets else preset)
    steps = 1 + len(final_presets)

    def part(k: int) -> Callable[[float], None]:
        return lambda f: progress((k + f) / steps) if progress else None

    res = render.render(project, preset, version, encoder, progress=part(0))
    tl = timeline.compile_version(project, project.load_version(res.version))
    loud = tl.effects.get("loudness")
    found = check.check_render(project, Path(res.path), loud["target_lufs"] if loud else render.PRESETS[preset].loudness,
                               loud["true_peak"] if loud else -1.0, tl.effects.get("fade"), tl)
    found += check.check_edit(project, res.version, target)
    problems = [f for f in found if f.level == "problem"]
    notes = [f for f in found if f.level == "note"]

    lines = [f"Version {res.version}: {res.duration:.1f}s preview at {res.width}x{res.height} -> {Path(res.path).name}",
             f"{'PASS' if not problems else 'PROBLEMS'}: {len(problems)} problem(s), {len(notes)} note(s) (checked as '{target}')."]
    lines += [f"- PROBLEM: {f.text}" for f in problems[:12]]
    lines += [f"- note: {f.text}" for f in notes[:6]]
    if len(notes) > 6:
        lines.append(f"- ... {len(notes) - 6} more note(s)")
    lines += [f"- warning: {w}" for w in res.warnings[:5]]

    info = media.inspect(res.path)
    picks = _picks(tl, info.duration, problems)
    sheets = frames.make_sheets(res.path, info, picks, project.frames_dir(), f"review-v{res.version}")
    lines.append(f"Contact sheet: {len(picks)} frames (problems first, then the main visual changes).")

    if final_presets:
        if problems:
            lines.append(f"Final renders ({', '.join(final_presets)}) skipped because of the problems above.")
        else:
            for k, name in enumerate(final_presets, start=1):
                final = render.render(project, name, res.version, encoder, progress=part(k))
                loud_found = [f for f in check.check_render(project, Path(final.path),
                                                            loud["target_lufs"] if loud else render.PRESETS[name].loudness,
                                                            loud["true_peak"] if loud else -1.0, tl.effects.get("fade"), tl)
                              if f.level == "problem"]
                status = "OK" if not loud_found else "; ".join(f.text for f in loud_found)
                lines.append(f"Final '{name}': {final.path} ({final.width}x{final.height}, {final.duration:.1f}s) - {status}")
    return ReviewResult("\n".join(lines), sheets[:1])
