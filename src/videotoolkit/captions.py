"""Build an ASS subtitle file for captions and on-screen text.

Caption words come from the transcript in source time and are mapped through
the timeline, so captions follow every cut, speed change and transition.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from functools import cache
from typing import Any

from . import analysis
from .project import Project
from .timeline import Timeline


VERTICAL_SCALE = 1.3


@dataclass
class Line:
    start: float
    end: float
    words: list[tuple[str, float, float]]  # (word, out_start, out_end)
    rows: list[int]  # number of words on each row


@cache
def default_font() -> str:
    try:
        out = subprocess.run(["fc-match", "-f", "%{family[0]}", "sans:bold"], capture_output=True, text=True, timeout=5).stdout
        if out.strip():
            return out.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "Arial"


def safe_margin(position: str, canvas: tuple[int, int]) -> float:
    """Default distance from the edge, clear of the buttons and labels social apps draw on vertical video."""
    w, h = canvas
    vertical = h > w * 1.2
    if position == "bottom":
        return 0.24 if vertical else 0.08
    if position == "top":
        return 0.14 if vertical else 0.06
    return 0.0


def _ass_color(hex_color: str, alpha: float = 1.0) -> str:
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    a = round((1 - alpha) * 255)
    return f"&H{a:02X}{b}{g}{r}".upper()


def _escape(text: str) -> str:
    text = text.replace("\\N", "\n").replace("\\n", "\n")  # accept subtitle-style line breaks typed as text
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def caption_lines(project: Project, tl: Timeline, p: dict[str, Any], max_chars: int = 42) -> list[Line]:
    """Group the words that survive the edit into captions, in output time.

    Each caption has at most `lines` rows; a row holds at most `words_per_line` words and
    `max_chars` characters. A new caption also starts after a pause or at the end of a sentence.
    """
    sids = list(project.data.sources) if p["source"] == "all" else [p["source"]]
    words: list[tuple[str, float, float]] = []
    for sid in sids:
        for text, ws, we in analysis.words(project, sid):
            # A word is shown if its middle survives the edit; its timing is clamped to the kept part.
            span = tl.kept_span(sid, ws, we)
            if span is None:
                continue
            a, b = span
            words.append((text, a, max(b, a + 0.05)))
    words.sort(key=lambda w: w[1])
    words = _join_fragments(words)
    words = _apply_replacements(words, p.get("replace") or [])

    lines: list[Line] = []
    rows: list[list[tuple[str, float, float]]] = []

    def flush() -> None:
        if rows:
            flat = [w for r in rows for w in r]
            lines.append(Line(flat[0][1], flat[-1][2], flat, [len(r) for r in rows]))
            rows.clear()

    for w in words:
        last = rows[-1][-1] if rows else None
        if last and (w[1] - last[2] > p["max_gap"] or last[0][-1:] in ".?!"):
            flush()
        row = rows[-1] if rows else None
        fits = row is not None and len(row) < p["words_per_line"] and \
            len(" ".join(x[0] for x in row)) + 1 + len(w[0]) <= max_chars
        if not fits:
            if len(rows) >= p["lines"]:
                flush()
            rows.append([])
        rows[-1].append(w)
    flush()
    # Keep each caption up until the next one starts, if the gap is short.
    for a, b in zip(lines, lines[1:], strict=False):
        if b.start - a.end < p["max_gap"]:
            a.end = b.start
    return lines


def _join_fragments(words: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    """Whisper splits hyphenated words ('21', '-year', '-old'); show them as one word."""
    out: list[tuple[str, float, float]] = []
    for w in words:
        if out and w[0][:1] in "-'" and len(w[0]) > 1 and w[1] - out[-1][2] < 0.15:
            prev = out[-1]
            out[-1] = (prev[0] + w[0], prev[1], w[2])
        else:
            out.append(w)
    return out


def _norm(word: str) -> str:
    return word.lower().strip(".,!?;:\"'()")


def _apply_replacements(words: list[tuple[str, float, float]], pairs: list) -> list[tuple[str, float, float]]:
    """Replace whole-word phrases, spreading the new words over the old words' time."""
    for heard, shown in pairs:
        target = [_norm(w) for w in heard.split()]
        new_words = shown.split()
        if not target or not new_words:
            continue
        out, i = [], 0
        while i < len(words):
            if [_norm(w[0]) for w in words[i:i + len(target)]] == target:
                a, b = words[i][1], words[i + len(target) - 1][2]
                tail = words[i + len(target) - 1][0]
                punct = tail[len(tail.rstrip(".,!?;:")):]
                step = (b - a) / len(new_words)
                for k, nw in enumerate(new_words):
                    text = nw + (punct if k == len(new_words) - 1 and not nw.endswith(punct) else "")
                    out.append((text, a + k * step, a + (k + 1) * step))
                i += len(target)
            else:
                out.append(words[i])
                i += 1
        words = out
    return words


def _rows(parts: list[str], sizes: list[int]) -> str:
    out, i = [], 0
    for n in sizes:
        out.append(" ".join(parts[i:i + n]))
        i += n
    return "\\N".join(out)


def build(project: Project, tl: Timeline, canvas: tuple[int, int]) -> tuple[str | None, list[str]]:
    """Return (ASS text or None if there is nothing to draw, warnings)."""
    caps = tl.effects.get("captions")
    texts = tl.effects.get("text", [])
    if not caps and not texts:
        return None, []
    w, h = canvas
    warnings: list[str] = []
    styles: list[str] = []
    events: list[str] = []
    font = default_font()

    if caps:
        p = dict(caps)
        if h > w * 1.2:
            # Vertical video: bigger text and shorter lines, so one recipe suits both shapes.
            p["font_size"] *= VERTICAL_SCALE
            p["words_per_line"] = min(p["words_per_line"], 4)
        fs = round(p["font_size"] * h)
        outline = round(p["outline"] * fs, 1)
        align = {"bottom": 2, "middle": 5, "top": 8}[p["position"]]
        margin = p["margin"] if p["margin"] is not None else safe_margin(p["position"], canvas)
        border_style, back = (3, _ass_color("#000000", p["box_opacity"])) if p["box"] else (1, _ass_color("#000000", 0.5))
        styles.append(
            f"Style: Caption,{p['font'] or font},{fs},{_ass_color(p['color'])},{_ass_color(p['color'])},"
            f"{_ass_color(p['outline_color'])},{back},-1,0,0,0,100,100,0,0,{border_style},"
            f"{outline if not p['box'] else max(4, fs // 6)},0,{align},{round(w * 0.06)},{round(w * 0.06)},{round(margin * h)},1"
        )
        # Characters that fit across: bold sans averages ~0.55 em per character, plus the outline.
        usable = w - 2 * round(w * 0.06)
        max_chars = max(8, int(usable / (fs * 0.56 + 2 * outline)))
        lines = caption_lines(project, tl, p, max_chars)
        if not lines:
            warnings.append("Captions are on, but there is no transcript (or every word was cut). Run analyze with transcript.")
        for line in lines:
            shown = [x[0].upper() if p["uppercase"] else x[0] for x in line.words]
            if p["highlight_color"]:
                hl = _ass_color(p["highlight_color"])
                for i, (_, ws, _we) in enumerate(line.words):
                    end = line.words[i + 1][1] if i + 1 < len(line.words) else line.end
                    parts = [(f"{{\\c{hl}}}{_escape(x)}{{\\r}}" if j == i else _escape(x)) for j, x in enumerate(shown)]
                    events.append(f"Dialogue: 0,{_time(ws)},{_time(end)},Caption,,0,0,0,,{_rows(parts, line.rows)}")
            else:
                events.append(f"Dialogue: 0,{_time(line.start)},{_time(line.end)},Caption,,0,0,0,,"
                              f"{_rows([_escape(x) for x in shown], line.rows)}")

    positions = {  # alignment (numpad layout), horizontal margin fraction, vertical margin fraction
        "center": (5, 0.05, 0.0), "top": (8, 0.05, 0.08), "bottom": (2, 0.05, 0.1),
        "lower_third": (1, 0.06, 0.2), "top_left": (7, 0.04, 0.05), "top_right": (9, 0.04, 0.05),
        "bottom_left": (1, 0.04, 0.06), "bottom_right": (3, 0.04, 0.06),
    }
    for n, t in enumerate(texts):
        if t.get("at") is not None:
            window = t["until"] if t.get("until") is not None else t["at"] + t["duration"]
            start = tl.map_source_from(t["source"], t["at"], window)
            if start is None:
                warnings.append(f"Text '{t['text'][:30]}' is attached to {t['source']} {t['at']:.2f}s, which was cut, so it isn't shown.")
                continue
            t = {**t, "start": start}
            if t.get("until") is not None:
                end = tl.map_source_until(t["source"], t["until"])
                if end is not None and end > start:
                    t["duration"] = end - start
        if t["start"] >= tl.duration:
            warnings.append(f"Text '{t['text'][:30]}' starts after the video ends ({tl.duration:.1f}s), so it won't show.")
            continue
        align, mx, my = positions[t["position"]]
        fs = round(t["font_size"] * h)
        border_style = 3 if t["box"] else 1
        back = _ass_color(t["box_color"], t["box_opacity"])
        styles.append(
            f"Style: Text{n},{t['font'] or font},{fs},{_ass_color(t['color'])},{_ass_color(t['color'])},"
            f"&H00000000,{back},-1,0,0,0,100,100,0,0,{border_style},"
            f"{max(4, fs // 6) if t['box'] else round(t['outline'] * fs, 1)},0,{align},{round(mx * w)},{round(mx * w)},{round(my * h)},1"
        )
        fade = round(t["fade"] * 1000)
        end = min(t["start"] + t["duration"], tl.duration)
        events.append(f"Dialogue: 1,{_time(t['start'])},{_time(end)},Text{n},,0,0,0,,{{\\fad({fade},{fade})}}{_escape(t['text'])}")

    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {w}\nPlayResY: {h}\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
    )
    body = "\n".join(styles) + "\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    return header + body + "\n".join(events) + "\n", warnings


def srt(project: Project, tl: Timeline, p: dict[str, Any]) -> str:
    """Captions as an SRT file, for uploading to YouTube or importing into an editor."""
    out = []
    for n, line in enumerate(caption_lines(project, tl, p), start=1):
        def ts(t: float) -> str:
            ms = int(round(max(0.0, t) * 1000))
            h, ms = divmod(ms, 3600000)
            m, ms = divmod(ms, 60000)
            s, ms = divmod(ms, 1000)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
        out.append(f"{n}\n{ts(line.start)} --> {ts(line.end)}\n{' '.join(w[0] for w in line.words)}\n")
    return "\n".join(out)
