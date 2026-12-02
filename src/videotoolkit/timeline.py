"""Turn a recipe into the list of source segments that will play.

All cut operations are expressed in *source* time, so the analysis results
(transcripts, silences) always line up, and the order of cut steps doesn't
matter. Segment edges are snapped to the output frame grid so audio and
video stay exactly the same length after every cut.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction

from . import analysis
from .project import Project, Version

STANDARD_RATES = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
                  Fraction(50), Fraction(60000, 1001), Fraction(60)]


@dataclass
class Segment:
    source: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Timeline:
    segments: list[Segment]
    fps: Fraction
    warnings: list[str] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return sum(s.duration for s in self.segments)

    def summary(self) -> str:
        return f"{len(self.segments)} segment(s), {self.duration:.2f}s at {float(self.fps):.3g} fps"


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


# ---- compile ---------------------------------------------------------------------


def compile_version(project: Project, version: Version | None = None) -> Timeline:
    version = version or project.load_version()
    fps = output_fps(project)
    frame = 1 / float(fps)
    warnings: list[str] = []
    steps = [s for s in version.steps if s.enabled]

    order = list(project.data.sources)
    for step in steps:
        if step.op == "sequence":
            for sid in step.params["order"]:
                project.source(sid)
            order = list(step.params["order"])

    segments: list[Segment] = []
    for sid in order:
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
                for a, b in analysis.silences(project, sid, p["threshold_db"], p["min_silence"]):
                    a2 = a + pad if a > 0.01 else a  # no padding needed at the very start
                    b2 = b - pad if b < src.info.duration - 0.01 else b  # ...or at the very end
                    if b2 > a2:
                        removals.append((a2, b2))

        for a, b in _subtract(keep, removals):
            # Snap to the frame grid; drop slivers shorter than two frames.
            fa, fb = math.ceil(a / frame - 1e-6), math.floor(b / frame + 1e-6)
            if fb - fa >= 2:
                segments.append(Segment(sid, round(fa * frame, 6), round(fb * frame, 6)))

    if not segments:
        warnings.append("Nothing is left to play: every part of the footage has been cut.")
    return Timeline(segments, fps, warnings)
