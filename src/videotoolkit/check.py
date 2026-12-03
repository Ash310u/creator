"""Automatic quality checks on an edit and on a rendered file.

Checks on the edit (no render needed): words clipped by a cut, very short
flashes between cuts, captions outside the safe area, and timeline warnings.
Checks on a render: audio/video length, black or frozen video, loudness and
peaks against the target.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import analysis, captions, ffmpeg, media, render, timeline
from .project import Project, ProjectError

FLASH = 0.3  # seconds; shorter shots between cuts look like glitches
CLIP_MARGIN = 0.04  # a cut this far inside a word counts as clipping it


@dataclass
class Finding:
    level: str  # "problem" or "note"
    text: str
    time: float | None = None  # output time it happens at, if it has one


def check_edit(project: Project, version: int | None = None, preset: str | None = None) -> list[Finding]:
    tl = timeline.compile_version(project, project.load_version(version))
    found = [Finding("note", w) for w in tl.warnings]

    # Words clipped at cut edges.
    words_by_source = {sid: analysis.words(project, sid) for sid in project.data.sources}
    for i, seg in enumerate(tl.segments):
        edges = []
        if i > 0 and not seg.joined:
            edges.append(("start", seg.start, seg.out_start))
        nxt = tl.segments[i + 1] if i + 1 < len(tl.segments) else None
        if nxt is not None and not nxt.joined:
            edges.append(("end", seg.end, seg.out_end))
        for _, edge, out_t in edges:
            for w, ws, we in words_by_source.get(seg.source, []):
                if ws + CLIP_MARGIN < edge < we - CLIP_MARGIN:
                    found.append(Finding("problem", f"Cut at {out_t:.2f}s (source {seg.source} {edge:.2f}s) clips the word '{w}'.", out_t))
    if not any(words_by_source.values()):
        found.append(Finding("note", "No transcript, so cuts were not checked for clipped words."))

    # Very short shots between cuts.
    run_start, run_len = 0, 0.0
    for i, seg in enumerate(tl.segments):
        if i > 0 and not seg.joined:
            if run_len < FLASH and run_start > 0:
                found.append(Finding("problem", f"Very short shot ({run_len:.2f}s) at {tl.segments[run_start].out_start:.2f}s looks like a glitch.",
                                     tl.segments[run_start].out_start))
            run_start, run_len = i, 0.0
        run_len += seg.out_duration

    # Captions and text in the safe area of the target shape.
    if preset:
        p = render.PRESETS.get(preset)
        if not p:
            raise ProjectError(f"Unknown preset '{preset}'.")
        canvas = render.canvas_size(project, p)
        caps = tl.effects.get("captions")
        if caps and caps["margin"] is not None and caps["position"] in ("bottom", "top"):
            safe = captions.safe_margin(caps["position"], canvas)
            if caps["margin"] < safe * 0.8:
                found.append(Finding("problem", f"Captions sit {caps['margin']:.0%} from the {caps['position']}; on '{preset}' keep at least "
                                                f"{safe:.0%} so app buttons don't cover them (or leave margin empty for automatic)."))
        if p.vertical:
            for t in tl.effects.get("text", []):
                window = t["until"] if t.get("until") is not None else (t.get("at") or 0) + t["duration"]
                if t.get("at") is not None and tl.map_source_from(t["source"], t["at"], window) is None:
                    continue  # its moment was cut, so it isn't shown
                if t["position"] in ("bottom", "bottom_left", "bottom_right", "lower_third"):
                    found.append(Finding("note", f"Text '{t['text'][:30]}' is near the bottom; on vertical video app buttons may cover it."))
        if p.max_duration and tl.duration > p.max_duration:
            found.append(Finding("problem", f"Video is {tl.duration:.0f}s, longer than the usual {p.max_duration:.0f}s limit for '{preset}'."))
    return found


_BLACK = re.compile(r"black_start:([\d.]+) black_end:([\d.]+)")
_FREEZE_START = re.compile(r"freeze_start: ([\d.]+)")
_FREEZE_END = re.compile(r"freeze_end: ([\d.]+)")


def _silent_source(project: Project, sid: str) -> bool:
    """A source with no sound, such as a title or end card: dark frames there are designed, not a fault."""
    src = project.source(sid)
    if not src.info.has_audio:
        return True
    return sum(b - a for a, b in analysis.silences(project, sid)) >= 0.95 * src.info.duration


def check_render(project: Project, path: Path, target_lufs: float | None, true_peak: float, fades: dict | None,
                 tl: timeline.Timeline | None = None) -> list[Finding]:
    found: list[Finding] = []
    info = media.inspect(path)
    found += [Finding("problem", w) for w in render.sync_warnings(path, timeline.output_fps(project))]

    err = ffmpeg.run([
        "-i", str(path), "-vf", "blackdetect=d=0.2:pix_th=0.10,freezedetect=n=-60dB:d=2", "-an", "-f", "null", "-",
    ]).stderr
    fade_in = (fades or {}).get("fade_in", 0) + 0.1
    fade_out_start = info.duration - (fades or {}).get("fade_out", 0) - 0.1
    for a, b in ((float(x), float(y)) for x, y in _BLACK.findall(err)):
        if b <= fade_in or a >= fade_out_start:
            continue  # an intended fade
        where = tl.map_output((a + b) / 2) if tl else None
        if where and _silent_source(project, where[0]):
            found.append(Finding("note", f"Dark picture from {a:.2f}s to {b:.2f}s, from the silent clip {where[0]} (a card or title?).", a))
            continue
        found.append(Finding("problem", f"Black video from {a:.2f}s to {b:.2f}s.", (a + b) / 2))
    starts = [float(x) for x in _FREEZE_START.findall(err)]
    ends = [float(x) for x in _FREEZE_END.findall(err)] + [info.duration]
    for a, b in zip(starts, ends, strict=False):
        found.append(Finding("note", f"Picture doesn't change from {a:.2f}s to {b:.2f}s (fine for a still or a slide; otherwise check).", a))

    if info.has_audio:
        err = ffmpeg.run(["-i", str(path), "-vn", "-af", "loudnorm=print_format=json", "-f", "null", "-"]).stderr
        loud = json.loads(err[err.rindex("{"): err.rindex("}") + 1])
        lufs, peak = float(loud["input_i"]), float(loud["input_tp"])
        if target_lufs is not None and abs(lufs - target_lufs) > 1.0:
            found.append(Finding("problem", f"Loudness is {lufs:.1f} LUFS; target is {target_lufs:g}."))
        if peak > true_peak + 0.5:
            found.append(Finding("problem", f"Audio peaks at {peak:.1f} dBTP (limit {true_peak:g}); it may distort."))
        found.append(Finding("note", f"Audio: {lufs:.1f} LUFS, peak {peak:.1f} dBTP."))
    else:
        found.append(Finding("problem", "The render has no audio."))
    return found


def report(findings: list[Finding]) -> str:
    problems = [f for f in findings if f.level == "problem"]
    notes = [f for f in findings if f.level == "note"]
    lines = [f"{'PASS' if not problems else 'PROBLEMS FOUND'}: {len(problems)} problem(s), {len(notes)} note(s)."]
    lines += [f"- PROBLEM: {f.text}" for f in problems]
    lines += [f"- note: {f.text}" for f in notes]
    return "\n".join(lines)


def run(project: Project, render_path: str | None = None, version: int | None = None, preset: str | None = None) -> str:
    return report(findings_for(project, render_path, version, preset))


def findings_for(project: Project, render_path: str | None = None, version: int | None = None,
                 preset: str | None = None) -> list[Finding]:
    findings: list[Finding] = []
    if render_path:
        path = project.render_file(render_path)
        m = re.match(r"v(\d+)-(.+?)(-\d+)?$", path.stem)
        if m:
            version = version or int(m.group(1))
            preset = preset or m.group(2)
        tl = timeline.compile_version(project, project.load_version(version))
        loud = tl.effects.get("loudness")
        p = render.PRESETS.get(preset or "", None)
        target = loud["target_lufs"] if loud else (p.loudness if p else None)
        peak = loud["true_peak"] if loud else -1.0
        findings += check_render(project, path, target, peak, tl.effects.get("fade"), tl)
    findings += check_edit(project, version, preset)
    return findings
