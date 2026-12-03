"""Build an edit from a script with visual markers, in one step.

The script is the narration text with markers placed before the word where
something should happen:

    [title: Stephen Hawking] [image: starchild] Stephen Hawking was born in Oxford...
    [chapter: 1963] At twenty-one he was told he had two years to live.
    [video: clips/lab.mp4] In the lab ...   [end] Back on the speaker.

The script is lined up with the transcript's word timings, so every marker
lands on its word. Visuals last until the next visual (or [end]) and
cross-dissolve; chapters and titles stay attached to their words, so later
cuts keep everything in sync. Where the transcript misheard a word, the
captions show the script's spelling.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import analysis, ops, paths, stills
from .project import Project, ProjectError, Step

GROUP = "script"
MARKER = re.compile(r"\[(\w+)(?:\s*:\s*([^\]]*))?\]")
TOKEN = re.compile(r"[\w']+")
VISUAL = {"image", "video", "broll"}
KINDS = VISUAL | {"chapter", "title", "text", "end"}
MEDIA_EXTS = stills.IMAGE_EXTS | {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


@dataclass
class Marker:
    kind: str
    value: str
    token: int  # index of the script word it is attached to
    line: int


def _norm(token: str) -> str:
    return token.lower().replace("'", "")


def parse(text: str) -> tuple[list[str], list[Marker]]:
    """Split a script into spoken words and markers. Lines starting with '#' are notes."""
    tokens: list[str] = []
    markers: list[Marker] = []
    for n, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        pos = 0
        for m in MARKER.finditer(line):
            tokens += TOKEN.findall(line[pos:m.start()])
            kind = m.group(1).lower()
            if kind not in KINDS:
                raise ProjectError(f"Line {n}: unknown marker [{m.group(1)}]. Use one of: {', '.join(sorted(KINDS))}.")
            value = (m.group(2) or "").strip()
            if kind != "end" and not value:
                raise ProjectError(f"Line {n}: [{kind}] needs a value, e.g. [{kind}: ...].")
            markers.append(Marker(kind, value, len(tokens), n))
            pos = m.end()
        tokens += TOKEN.findall(line[pos:])
    return tokens, markers


def align(script_tokens: list[str], words: list[list]) -> tuple[list[int | None], list[tuple[float, float]], list[tuple[str, str]]]:
    """Map each script token to a transcript token.

    Returns (script index -> transcript token index or None, transcript token times,
    caption fixes as [heard, script spelling] pairs for small mismatches).
    """
    t_tokens: list[str] = []
    t_times: list[tuple[float, float]] = []
    for w, a, b in words:
        for piece in TOKEN.findall(w):
            t_tokens.append(piece)
            t_times.append((a, b))
    sm = difflib.SequenceMatcher(None, [_norm(t) for t in script_tokens], [_norm(t) for t in t_tokens], autojunk=False)
    mapping: list[int | None] = [None] * len(script_tokens)
    fixes: list[tuple[str, str]] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + k
        elif op == "replace":
            # A mishearing: the words still line up in time; spread them over the heard words.
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + min(j2 - j1 - 1, k * (j2 - j1) // (i2 - i1))
            if i2 - i1 <= 4 and j2 - j1 <= 4:
                heard = " ".join(t_tokens[j1:j2])
                shown = " ".join(script_tokens[i1:i2])
                if _norm(heard.replace(" ", "")) != _norm(shown.replace(" ", "")):
                    fixes.append((heard, shown))
    return mapping, t_times, fixes


def _time_of(token: int, mapping: list[int | None], times: list[tuple[float, float]]) -> float | None:
    for k in range(token, min(len(mapping), token + 12)):
        if mapping[k] is not None:
            return times[mapping[k]][0]
    for k in range(min(token, len(mapping)) - 1, max(-1, token - 12), -1):
        if mapping[k] is not None:
            return times[mapping[k]][1]
    return None


def _find_media(value: str, assets_dir: Path | None) -> Path:
    candidate = Path(value).expanduser()
    tries = [candidate] if candidate.is_absolute() else ([assets_dir / candidate] if assets_dir else []) + [candidate]
    for c in tries:
        if c.is_file():
            return paths.resolve(c, must_exist=True)
    if assets_dir and not candidate.suffix:
        found = sorted(f for f in assets_dir.rglob(f"{value}.*") if f.suffix.lower() in MEDIA_EXTS)
        if found:
            return paths.resolve(found[0], must_exist=True)
    raise FileNotFoundError(value)


def build_steps(project: Project, script_text: str, source: str = "A", assets_dir: str | None = None,
                dissolve: float = 0.5, chapter_seconds: float = 4.0, title_seconds: float = 4.0,
                chapter_style: str = "label", motion_amount: float = 0.15) -> tuple[list[Step], dict[str, Any]]:
    """Recipe steps for the script's markers, plus a report. Doesn't save anything."""
    project.source(source)
    words = analysis.words(project, source)
    if not words:
        raise ProjectError(f"Source {source} has no transcript yet.")
    tokens, markers = parse(script_text)
    if not markers:
        raise ProjectError("The script has no markers such as [image: ...], [chapter: ...] or [title: ...].")
    mapping, times, fixes = align(tokens, words)
    matched = sum(m is not None for m in mapping) / max(1, len(mapping))
    if matched < 0.5:
        raise ProjectError(f"Only {matched:.0%} of the script matches the transcript of {source}. Is this the right script and source?")
    base = paths.resolve(assets_dir, must_exist=True) if assets_dir else None

    timed: list[tuple[Marker, float]] = []
    unplaced, missing = [], []
    for m in markers:
        t = _time_of(m.token, mapping, times)
        if t is None:
            unplaced.append(f"line {m.line} [{m.kind}: {m.value}]")
        else:
            timed.append((m, t))
    end_of_speech = words[-1][2] + 0.6

    steps: list[Step] = []
    visuals = [(m, t) for m, t in timed if m.kind in VISUAL or m.kind == "end"]
    chapters = [(m, t) for m, t in timed if m.kind == "chapter"]
    for k, (m, t) in enumerate(visuals):
        if m.kind == "end":
            continue
        try:
            path = _find_media(m.value, base)
        except (FileNotFoundError, paths.PathNotAllowed):
            missing.append(f"line {m.line}: {m.value}")
            continue
        until = visuals[k + 1][1] if k + 1 < len(visuals) else end_of_speech
        if until - t < 0.3:
            continue
        params: dict[str, Any] = {"path": str(path), "source": source, "at": round(t, 3), "until": round(until, 3),
                                  "fade": dissolve}
        if stills.is_image(path):
            params["motion_amount"] = motion_amount
        steps.append(Step(id=project.new_step_id(), op="broll", params=ops.validate("broll", params), group=GROUP))
    for k, (m, t) in enumerate(chapters):
        nxt = chapters[k + 1][1] if k + 1 < len(chapters) else None
        until = min(t + chapter_seconds, nxt) if nxt else t + chapter_seconds
        params = {"preset": chapter_style, "text": m.value, "source": source, "at": round(t, 3), "until": round(until, 3)}
        steps.append(Step(id=project.new_step_id(), op="text", params=ops.validate("text", params), group=GROUP))
    for m, t in timed:
        if m.kind in ("title", "text"):
            params = {"preset": "title"} if m.kind == "title" else {"position": "center"}
            params |= {"text": m.value.replace("\\n", "\n"), "source": source, "at": round(t, 3), "until": round(t + title_seconds, 3)}
            steps.append(Step(id=project.new_step_id(), op="text", params=ops.validate("text", params), group=GROUP))
    if missing:
        raise ProjectError("Media not found (give a path, or a name inside assets_dir):\n" + "\n".join(missing))
    report = {
        "matched": matched,
        "visuals": sum(1 for s in steps if s.op == "broll"),
        "chapters": len(chapters),
        "titles": sum(1 for m, _ in timed if m.kind in ("title", "text")),
        "unplaced": unplaced,
        "fixes": fixes,
    }
    return steps, report


def apply(project: Project, script_text: str, source: str = "A", assets_dir: str | None = None,
          style_name: str | None = None, music: str | None = None, overrides: dict[str, dict[str, Any]] | None = None,
          based_on: int | None = None, **options: Any) -> tuple[Any, str]:
    """Replace the script-made steps of the current version and save a new version."""
    from . import style as style_mod

    current = project.load_version()
    new_steps, report = build_steps(project, script_text, source, assets_dir, **options)
    steps = [s.model_copy(deep=True) for s in current.steps if s.group != GROUP] + new_steps
    log = []
    if style_name:
        steps, log = style_mod.style_steps(project, steps, style_name, music, overrides)
    # Captions follow the script's spelling where the transcript misheard a word.
    caps = next((s for s in steps if s.op == "captions"), None)
    if caps and report["fixes"]:
        known = {tuple(x) for x in caps.params.get("replace", [])}
        merged = list(caps.params.get("replace", [])) + [list(f) for f in report["fixes"] if tuple(f) not in known]
        caps.params = ops.validate("captions", {**caps.params, "replace": merged[:100]})
    version = project.commit(steps, "Built from script" + (f" with style '{style_name}'" if style_name else ""),
                             based_on if based_on is not None else current.version)
    lines = [f"Saved version {version.version}: {report['visuals']} visual(s), {report['chapters']} chapter title(s), "
             f"{report['titles']} title(s); script matched the transcript at {report['matched']:.0%}."]
    if log:
        lines.append("Style: " + "; ".join(log) + ".")
    if report["fixes"]:
        shown = ", ".join(f"'{a}'->'{b}'" for a, b in report["fixes"][:8])
        lines.append(f"Captions use the script's spelling for {len(report['fixes'])} misheard phrase(s): {shown}"
                     + (" ..." if len(report["fixes"]) > 8 else "") + ("" if caps else ". There is no captions step yet: add captions (or a style) and run this again to use them."))
    if report["unplaced"]:
        lines.append("Couldn't place (no matching words nearby): " + "; ".join(report["unplaced"]))
    return version, "\n".join(lines)

