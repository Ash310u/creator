"""Turn a recipe into the list of source segments that will play.

All cut operations are expressed in *source* time, so the analysis results
(transcripts, silences) always line up, and the order of cut steps doesn't
matter. Segment edges are snapped to the output frame grid so audio and
video stay exactly the same length after every cut.

The timeline also maps source times to output times, which captions and
B-roll use so they stay attached to the right moment after any edit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from . import analysis
from .project import Project, Version

STANDARD_RATES = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
                  Fraction(50), Fraction(60000, 1001), Fraction(60)]

# Operations that change how the timeline is built. Everything else is an effect the renderer applies.
WORD_GUARD = 0.05  # seconds kept clear around every word when removing pauses
MIN_SCRAP = 0.3  # wordless pieces shorter than this, left between two removals, are dropped

STRUCTURAL = {"trim", "cut", "remove_silence", "sequence", "speed", "zoom", "transition"}


@dataclass
class Segment:
    source: str
    start: float
    end: float
    speed: float = 1.0
    zoom: tuple[float, float, float] | None = None  # (scale, x, y)
    joined: bool = False  # continues the previous segment without a cut
    out_start: float = 0.0

    @property
    def duration(self) -> float:
        """Length in source time."""
        return self.end - self.start

    @property
    def out_duration(self) -> float:
        return (self.end - self.start) / self.speed

    @property
    def out_end(self) -> float:
        return self.out_start + self.out_duration


@dataclass
class Transition:
    index: int  # between segments index-1 and index
    type: str
    duration: float


@dataclass
class Timeline:
    segments: list[Segment]
    fps: Fraction
    transitions: dict[int, Transition] = field(default_factory=dict)
    effects: dict[str, Any] = field(default_factory=dict)  # op name -> params, or list of params
    warnings: list[str] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.segments[-1].out_end if self.segments else 0.0

    def summary(self) -> str:
        text = f"{len(self.segments)} segment(s), {self.duration:.2f}s at {float(self.fps):.4g} fps"
        if self.transitions:
            text += f", {len(self.transitions)} transition(s)"
        return text

    def map_source(self, sid: str, t: float) -> float | None:
        """Output time at which source time `t` of `sid` plays, or None if it was cut."""
        for seg in self.segments:
            if seg.source == sid and seg.start <= t < seg.end:
                return seg.out_start + (t - seg.start) / seg.speed
        return None

    def map_source_from(self, sid: str, t: float, limit: float) -> float | None:
        """Output time of source time `t`; if it was cut, the start of the first kept part
        between `t` and `limit`. None if nothing in that window survives."""
        mapped = self.map_source(sid, t)
        if mapped is not None:
            return mapped
        after = [s.out_start for s in self.segments if s.source == sid and t <= s.start < limit]
        return min(after) if after else None

    def map_source_until(self, sid: str, t: float) -> float | None:
        """Output time of source time `t`; if it was cut, the end of the last kept part before it."""
        mapped = self.map_source(sid, t)
        if mapped is not None:
            return mapped
        before = [s.out_end for s in self.segments if s.source == sid and s.end <= t]
        return max(before) if before else None

    def kept_span(self, sid: str, start: float, end: float) -> tuple[float, float] | None:
        """Output start and end of a source interval whose middle survives the edit, else None."""
        mid = (start + end) / 2
        for seg in self.segments:
            if seg.source == sid and seg.start <= mid < seg.end:
                a, b = max(start, seg.start), min(end, seg.end)
                return seg.out_start + (a - seg.start) / seg.speed, seg.out_start + (b - seg.start) / seg.speed
        return None

    def map_output(self, t: float) -> tuple[str, float] | None:
        """Source and source time playing at output time `t`."""
        for seg in reversed(self.segments):
            if seg.out_start <= t < seg.out_end:
                return seg.source, seg.start + (t - seg.out_start) * seg.speed
        return None

    def cuts(self) -> list[int]:
        """Indexes of segments that start with a cut (not the first, not a continuation)."""
        return [i for i, s in enumerate(self.segments) if i > 0 and not s.joined]


def output_fps(project: Project) -> Fraction:
    """Frame rate of the first video source, snapped to a standard rate when close."""
    for src in project.data.sources.values():
        if src.info.has_video and src.info.fps:
            fps = src.info.fps_fraction
            nearest = min(STANDARD_RATES, key=lambda r: abs(float(r) - float(fps)))
            return nearest if abs(float(nearest) - float(fps)) / float(nearest) < 0.02 else fps
    return Fraction(30)


# ---- range arithmetic ------------------------------------------------------------


def _union(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _subtract(keep: list[tuple[float, float]], remove: list[tuple[float, float]]) -> list[tuple[float, float]]:
    result = []
    removal = _union(remove)
    for a, b in keep:
        cursor = a
        for ra, rb in removal:
            if rb <= cursor or ra >= b:
                continue
            if ra > cursor:
                result.append((cursor, ra))
            cursor = max(cursor, rb)
        if cursor < b:
            result.append((cursor, b))
    return result


def snap_to_words(start: float, end: float, words: list[list]) -> tuple[float, float]:
    """Adjust a cut so it never clips a word.

    A word more than half inside the cut is removed whole; a word less than
    half inside is kept whole.
    """
    s, e = start, end
    for _, ws, we in words:
        if we <= start or ws >= end:
            continue
        overlap = min(we, end) - max(ws, start)
        if (we - ws) <= 0 or overlap / (we - ws) >= 0.5:
            s, e = min(s, ws), max(e, we)
    for _, ws, we in words:
        if we <= s or ws >= e:
            continue
        overlap = min(we, end) - max(ws, start)
        if (we - ws) > 0 and overlap / (we - ws) < 0.5:
            if ws < s:
                s = we
            else:
                e = ws
    return (s, e) if e > s else (start, start)


def _covers(ranges: list[list[float]], t: float) -> bool:
    return not ranges or any(a <= t < b for a, b in ranges)


# ---- compile ---------------------------------------------------------------------


def _kept_ranges(project: Project, sid: str, steps, warnings: list[str]) -> list[tuple[float, float]]:
    src = project.source(sid)
    keep = [(0.0, src.info.duration)]
    removals: list[tuple[float, float]] = []
    words = None
    for step in steps:
        p = step.params
        if step.op == "trim" and p["source"] == sid:
            end = min(p["end"] or src.info.duration, src.info.duration)
            keep = [(max(a, p["start"]), min(b, end)) for a, b in keep if min(b, end) > max(a, p["start"])]
        elif step.op == "cut" and p["source"] == sid:
            if p["snap_to_words"] and words is None:
                words = analysis.words(project, sid)
                if not words:
                    warnings.append(f"Step {step.id}: no transcript for {sid}, so cut edges were not snapped to words.")
            for a, b in p["ranges"]:
                a, b = snap_to_words(a, b, words) if (p["snap_to_words"] and words) else (a, b)
                removals.append((a, b))
        elif step.op == "remove_silence" and p["source"] in ("all", sid):
            pad = p["padding"]
            found = analysis.silences(project, sid, p["threshold_db"], p["min_silence"])
            if p["source"] == "all" and sum(b - a for a, b in found) >= 0.95 * src.info.duration:
                continue  # a silent clip such as an end card or title: keep it whole
            if words is None:
                words = analysis.words(project, sid)
            # Quiet starts and ends of words can measure as silence: never cut into a spoken word.
            spoken = [(ws - WORD_GUARD, we + WORD_GUARD) for _, ws, we in words or []]
            for a, b in found:
                a2 = a + pad if a > 0.01 else a  # no padding needed at the very start
                b2 = b - pad if b < src.info.duration - 0.01 else b  # ...or at the very end
                if b2 > a2:
                    removals += [r for r in _subtract([(a2, b2)], spoken) if r[1] - r[0] >= 0.1]
    kept = _subtract(keep, removals)
    # In speech footage, drop leftover scraps of pause between two removals: short and wordless.
    # Without a transcript we can't tell a scrap from a deliberate quick shot, so keep everything.
    all_words = words if words is not None else analysis.words(project, sid)
    if not all_words:
        return kept
    return [(a, b) for a, b in kept if b - a >= MIN_SCRAP or any(ws < b and we > a for _, ws, we in all_words)]


def compile_version(project: Project, version: Version | None = None) -> Timeline:
    version = version or project.load_version()
    fps = output_fps(project)
    frame = 1 / float(fps)
    warnings: list[str] = []
    steps = [s for s in version.steps if s.enabled]

    order = list(project.data.sources)
    for step in steps:
        if step.op == "sequence":
            order = [project.source(sid).id for sid in step.params["order"]]

    segments: list[Segment] = []
    for sid in order:
        speeds = [s.params for s in steps if s.op == "speed" and s.params["source"] == sid]
        zooms = [s.params for s in steps if s.op == "zoom" and s.params["source"] == sid]
        bounds = sorted({t for p in speeds + zooms for r in p["ranges"] for t in r})
        for a, b in _kept_ranges(project, sid, steps, warnings):
            # Split at speed/zoom boundaries; the pieces play back to back without a cut.
            edges = [a, *[t for t in bounds if a < t < b], b]
            prev_kept = False  # the previous piece of this range was kept, so this one continues it
            for pa, pb in zip(edges, edges[1:], strict=False):
                mid = (pa + pb) / 2
                speed = next((p["factor"] for p in reversed(speeds) if _covers(p["ranges"], mid)), 1.0)
                zoom = next(((p["scale"], p["x"], p["y"]) for p in reversed(zooms) if _covers(p["ranges"], mid)), None)
                joined = prev_kept
                start = segments[-1].end if joined else math.ceil(pa / frame - 1e-6) * frame
                # Whole output frames, so audio and video lengths match exactly.
                n = math.floor((pb - start) / speed / frame + 1e-6)
                if n < 2:
                    prev_kept = False
                    continue
                segments.append(Segment(sid, round(start, 6), round(start + n * frame * speed, 6), speed, zoom, joined))
                prev_kept = True

    timeline = Timeline(segments, fps, warnings=warnings)
    if not segments:
        warnings.append("Nothing is left to play: every part of the footage has been cut.")
        return timeline

    _place(timeline)  # output times without transitions, needed to match where='times'
    for step in steps:
        if step.op == "transition":
            _add_transitions(timeline, step.params, frame)
    _place(timeline)

    for step in steps:
        if step.op in STRUCTURAL:
            continue
        if step.op in ("text", "image", "broll"):
            timeline.effects.setdefault(step.op, []).append(step.params)
        elif step.op in ("volume", "clean_audio", "crop"):
            timeline.effects.setdefault(step.op, {})[step.params["source"]] = step.params
        else:
            timeline.effects[step.op] = step.params
    return timeline


def _add_transitions(tl: Timeline, p: dict[str, Any], frame: float) -> None:
    cuts = tl.cuts()
    if p["where"] == "sources":
        chosen = [i for i in cuts if tl.segments[i].source != tl.segments[i - 1].source]
    elif p["where"] == "all":
        chosen = cuts
    else:
        chosen = sorted({min(cuts, key=lambda i: abs(tl.segments[i].out_start - t)) for t in p["times"]}) if cuts else []
    for i in chosen:
        limit = min(tl.segments[i - 1].out_duration, tl.segments[i].out_duration) / 2
        d = min(p["duration"], limit)
        d = math.floor(d / frame + 1e-6) * frame
        if d < 2 * frame:
            tl.warnings.append(f"Cut at {tl.segments[i].out_start:.2f}s is too short for a transition; left as a cut.")
            tl.transitions.pop(i, None)
            continue
        if d < p["duration"] - 1e-6:
            tl.warnings.append(f"Transition at {tl.segments[i].out_start:.2f}s shortened to {d:.2f}s to fit the shots.")
        tl.transitions[i] = Transition(i, p["type"], round(d, 6))


def _place(tl: Timeline) -> None:
    out = 0.0
    for i, seg in enumerate(tl.segments):
        if i > 0:
            t = tl.transitions.get(i)
            out = tl.segments[i - 1].out_end - (t.duration if t else 0.0)
        seg.out_start = round(out, 6)
