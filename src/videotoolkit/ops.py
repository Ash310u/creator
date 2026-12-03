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
        default_factory=list, description="Ranges to remove, as [start, end] pairs in source seconds. "
        "For a single range you can give start and end instead."
    )
    start: float | None = Field(None, ge=0, exclude=True, description="Start of a single range to remove (alternative to ranges).")
    end: float | None = Field(None, gt=0, exclude=True, description="End of a single range to remove (alternative to ranges).")
    snap_to_words: bool = Field(
        True,
        description="Move cut edges to word boundaries so no kept word is clipped. "
        "A word more than half inside a range is removed whole. Needs a transcript.",
    )
    reason: str = Field("", max_length=200, description="Why this was cut, e.g. 'retake' or 'filler'.")

    @model_validator(mode="after")
    def _ranges(self):
        if self.start is not None or self.end is not None:
            if self.start is None or self.end is None:
                raise ValueError("give both start and end, or use ranges")
            self.ranges = [*self.ranges, (self.start, self.end)]
            self.start = self.end = None
        if not self.ranges:
            raise ValueError("give ranges, or start and end")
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


Pair = tuple[float, float]
HEX = r"^#[0-9A-Fa-f]{6}$"


def _check_ranges(ranges: list[Pair] | None) -> None:
    for a, b in ranges or []:
        if a < 0 or b <= a:
            raise ValueError(f"bad range [{a}, {b}]: need 0 <= start < end")


class SpeedParams(Params):
    source: str = Field("A", description="Source id.")
    ranges: list[Pair] = Field(default_factory=list, description="Source ranges to speed up or slow down. Empty = the whole source.")
    factor: float = Field(1.5, ge=0.25, le=4, description="Playback speed: 2 = twice as fast, 0.5 = half speed. Pitch is kept.")

    @model_validator(mode="after")
    def _r(self):
        _check_ranges(self.ranges)
        return self


class ZoomParams(Params):
    source: str = Field("A", description="Source id.")
    ranges: list[Pair] = Field(..., min_length=1, description="Source ranges to zoom into (a 'punch-in').")
    scale: float = Field(1.2, ge=1, le=3, description="Zoom amount: 1.2 = 20% closer.")
    x: float = Field(0.5, ge=0, le=1, description="Horizontal centre of the zoom: 0 = left edge, 1 = right edge.")
    y: float = Field(0.4, ge=0, le=1, description="Vertical centre of the zoom: 0 = top, 1 = bottom.")

    @model_validator(mode="after")
    def _r(self):
        _check_ranges(self.ranges)
        return self


class CropParams(Params):
    source: str = Field("A", description="Source id.")
    left: float = Field(0, ge=0, le=0.45, description="Fraction of the width removed on the left.")
    right: float = Field(0, ge=0, le=0.45, description="Fraction removed on the right.")
    top: float = Field(0, ge=0, le=0.45, description="Fraction removed at the top.")
    bottom: float = Field(0, ge=0, le=0.45, description="Fraction removed at the bottom.")


class ReframeParams(Params):
    mode: Literal["face", "center", "blur", "pad"] = Field(
        "face", description="How to fit footage into a different shape (e.g. 16:9 into a 9:16 Short): "
        "face = crop and follow the speaker's face; center = crop the middle; "
        "blur = whole frame over a blurred fill; pad = whole frame with black bars.")
    smoothing: float = Field(0.8, ge=0, le=1, description="How calmly the face-following crop moves: 0 = jumpy, 1 = very smooth.")
    offset_x: float = Field(0, ge=-1, le=1, description="Shift the crop left (-1) or right (+1) of the face or centre.")
    zoom: float = Field(1.0, ge=1, le=2, description="Extra zoom for the crop modes.")


class ColorParams(Params):
    intensity: float = Field(1.0, ge=0, le=1, description="Strength of the whole look: 0 = original colours, 1 = full look.")
    brightness: float = Field(0, ge=-0.3, le=0.3, description="Brightness shift.")
    contrast: float = Field(1, ge=0.5, le=1.5, description="Contrast multiplier.")
    saturation: float = Field(1, ge=0, le=2, description="Colour saturation: 0 = black and white.")
    warmth: float = Field(0, ge=-1, le=1, description="Colour temperature: -1 = cool/blue, +1 = warm/orange.")
    tint: float = Field(0, ge=-1, le=1, description="-1 = green, +1 = magenta.")
    fade: float = Field(0, ge=0, le=1, description="Lift the blacks for a faded, filmic look.")
    vignette: float = Field(0, ge=0, le=1, description="Darken the corners.")
    lut: str | None = Field(None, description="Path to a .cube LUT file applied after the adjustments.")
    lut_intensity: float = Field(1, ge=0, le=1, description="Strength of the LUT.")


class CaptionParams(Params):
    source: str = Field("all", description="Captions from this source's transcript, or 'all'.")
    words_per_line: int = Field(4, ge=1, le=12, description="Maximum words on one line.")
    lines: int = Field(1, ge=1, le=2, description="Lines shown at once.")
    position: Literal["bottom", "middle", "top"] = Field("bottom", description="Where captions sit.")
    margin: float | None = Field(None, ge=0, le=0.45, description="Distance from the edge as a fraction of height. Empty = automatic safe area (higher on vertical video, clear of app buttons).")
    font_size: float = Field(0.055, ge=0.02, le=0.15, description="Text height as a fraction of the video height.")
    font: str = Field("", max_length=80, description="Font family name. Empty = a bold sans-serif installed on this computer.")
    color: str = Field("#FFFFFF", pattern=HEX, description="Text colour, #RRGGBB.")
    outline_color: str = Field("#000000", pattern=HEX, description="Outline colour.")
    outline: float = Field(0.08, ge=0, le=0.3, description="Outline thickness relative to the font size.")
    box: bool = Field(False, description="Draw a box behind the text.")
    box_opacity: float = Field(0.6, ge=0, le=1, description="Opacity of the box.")
    highlight_color: str | None = Field(None, pattern=HEX, description="If set, the word being spoken is shown in this colour (karaoke style).")
    uppercase: bool = Field(False, description="Show captions in capitals.")
    max_gap: float = Field(0.7, ge=0.1, le=5, description="Start a new caption after a pause this long (seconds).")
    replace: list[tuple[str, str]] = Field(
        default_factory=list, max_length=100,
        description="Fix transcription mistakes in the captions: [heard, shown] pairs, matched as whole words "
        "ignoring case and punctuation, e.g. [['a LS', 'ALS'], ['hawkins', 'Hawking']].")


class TextParams(Params):
    text: str = Field(..., min_length=1, max_length=300, description="The text to show. Use a newline (or \\N) for a new line.")
    start: float = Field(0, ge=0, description="When it appears, in output seconds (time in the edited video).")
    source: str = Field("A", description="Source for 'at'.")
    at: float | None = Field(None, ge=0, description="Attach the text to this source time instead of 'start', so it stays with that moment "
                             "after other edits (and disappears if that moment is cut).")
    until: float | None = Field(None, gt=0, description="With 'at': source time the text stays until, so its length follows the edit. "
                                "Overrides duration.")
    duration: float = Field(3, ge=0.2, le=3600, description="How long it stays (seconds).")
    position: Literal["center", "top", "bottom", "lower_third", "top_left", "top_right", "bottom_left", "bottom_right"] = Field("center", description="Where it sits.")
    font_size: float = Field(0.08, ge=0.02, le=0.3, description="Text height as a fraction of the video height.")
    font: str = Field("", max_length=80, description="Font family. Empty = automatic.")
    color: str = Field("#FFFFFF", pattern=HEX, description="Text colour.")
    outline: float = Field(0.06, ge=0, le=0.3, description="Outline thickness relative to the font size.")
    box: bool = Field(False, description="Box behind the text.")
    box_color: str = Field("#000000", pattern=HEX, description="Box colour.")
    box_opacity: float = Field(0.6, ge=0, le=1, description="Box opacity.")
    fade: float = Field(0.3, ge=0, le=2, description="Fade in and out time (seconds).")


class ImageParams(Params):
    path: str = Field(..., description="Image file (PNG with transparency works best).")
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right", "center"] = Field("top_right", description="Corner or centre.")
    width: float = Field(0.12, ge=0.02, le=1, description="Width as a fraction of the video width.")
    opacity: float = Field(0.9, ge=0, le=1, description="Opacity.")
    margin: float = Field(0.03, ge=0, le=0.2, description="Gap from the edges, as a fraction of the video width.")
    start: float = Field(0, ge=0, description="When it appears (output seconds).")
    end: float | None = Field(None, gt=0, description="When it disappears (output seconds). Empty = until the end.")


class BrollParams(Params):
    path: str = Field(..., description="Video or still image to cut away to. Its audio is not used; the main audio continues. "
                      "Images get a slow pan-and-zoom (see 'motion').")
    source: str = Field("A", description="Source the cutaway is attached to.")
    at: float = Field(..., ge=0, description="Source time (seconds) where the cutaway starts, so it stays with that moment after other edits.")
    duration: float = Field(3, ge=0.2, le=120, description="Length of the cutaway (seconds), unless 'until' is given.")
    until: float | None = Field(None, gt=0, description="Source time the cutaway lasts until, so its length follows the "
                                "edit (e.g. the start of the next sentence). Overrides duration.")
    clip_start: float = Field(0, ge=0, description="Where to start inside the B-roll file (seconds).")
    fit: Literal["crop", "pad"] = Field("crop", description="crop = fill the frame; pad = show all of it with bars.")
    fade: float = Field(0, ge=0, le=2, description="Dissolve in and out (seconds). Overlap two B-roll clips by this much for a cross-dissolve.")
    motion: Literal["auto", "none", "zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down"] = Field(
        "auto", description="Images only: the slow camera move. auto = zoom in or out, alternating between images.")
    motion_amount: float = Field(0.15, ge=0, le=0.6, description="Images only: size of the move (0.15 = 15% zoom).")
    focus: Literal["face", "center"] = Field("face", description="Images only: aim the move at the largest face, or the centre.")
    focus_x: float | None = Field(None, ge=0, le=1, description="Images only: aim at this horizontal point instead (0 = left, 1 = right).")
    focus_y: float | None = Field(None, ge=0, le=1, description="Images only: aim at this vertical point instead (0 = top, 1 = bottom).")


TRANSITIONS = ["fade", "fadeblack", "fadewhite", "dissolve", "wipeleft", "wiperight", "wipeup", "wipedown",
               "slideleft", "slideright", "slideup", "slidedown", "circleopen", "circleclose", "radial",
               "smoothleft", "smoothright", "zoomin", "pixelize"]


class TransitionParams(Params):
    where: Literal["sources", "all", "times"] = Field(
        "sources", description="sources = where one source file changes to another; all = every cut; times = cuts nearest the given output times.")
    times: list[float] = Field(default_factory=list, description="Output times (seconds) for where='times'.")
    type: str = Field("fade", description="Transition style: " + ", ".join(TRANSITIONS) + ".")
    duration: float = Field(0.5, ge=0.1, le=2, description="Transition length (seconds). Overlaps the two shots, so the video gets shorter by this much.")

    @model_validator(mode="after")
    def _t(self):
        if self.type not in TRANSITIONS:
            raise ValueError(f"type must be one of {', '.join(TRANSITIONS)}")
        if self.where == "times" and not self.times:
            raise ValueError("where='times' needs times")
        return self


class FadeParams(Params):
    fade_in: float = Field(0.5, ge=0, le=5, description="Fade in from black at the start (seconds). 0 = none.")
    fade_out: float = Field(0.8, ge=0, le=5, description="Fade out to black at the end (seconds). 0 = none.")


class VolumeParams(Params):
    source: str = Field("A", description="Source id.")
    gain_db: float = Field(0, ge=-30, le=20, description="Volume change in dB: +6 is about twice as loud.")


class CleanAudioParams(Params):
    source: str = Field("all", description="Source id, or 'all'.")
    denoise: float = Field(0.5, ge=0, le=1, description="Background noise reduction: 0 = off, 1 = strong (may sound processed).")
    highpass: float = Field(80, ge=0, le=300, description="Remove rumble below this frequency (Hz). 0 = off.")


class MusicParams(Params):
    path: str = Field(..., description="Music file. You must have the rights to use it.")
    volume_db: float = Field(-20, ge=-40, le=0, description="Music level in dB.")
    duck: bool = Field(True, description="Lower the music automatically while someone speaks.")
    duck_db: float = Field(10, ge=3, le=30, description="How much the music drops under speech (dB).")
    start: float = Field(0, ge=0, description="When the music starts (output seconds).")
    clip_start: float = Field(0, ge=0, description="Where to start inside the music file (seconds).")
    fade_in: float = Field(1, ge=0, le=10, description="Music fade in (seconds).")
    fade_out: float = Field(2, ge=0, le=10, description="Music fade out at the end (seconds).")
    loop: bool = Field(True, description="Repeat the music if it is shorter than the video.")


class LoudnessParams(Params):
    target_lufs: float | None = Field(-14, ge=-30, le=-9, description="Final loudness target in LUFS. -14 suits YouTube, Shorts and Reels; -16 suits podcasts. Empty = don't normalise.")
    true_peak: float = Field(-1, ge=-3, le=0, description="Highest allowed peak (dBTP).")


# ---- registry -------------------------------------------------------------------


@dataclass(frozen=True)
class Op:
    name: str
    category: str
    summary: str
    params: type[Params]
    presets: dict[str, dict[str, Any]] = field(default_factory=dict)
    # One step per recipe (or per value of these keys). None = any number allowed.
    unique_by: tuple[str, ...] | None = None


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
        Op("sequence", "arrange", "Set the playback order of sources (default: the order they were added).", SequenceParams, unique_by=()),
        Op("speed", "time", "Speed up or slow down a source or parts of it.", SpeedParams,
           presets={"slow_motion": {"factor": 0.5}, "fast": {"factor": 1.5}, "timelapse": {"factor": 4}}),
        Op("zoom", "frame", "Punch in (zoom) on parts of a source.", ZoomParams,
           presets={"subtle": {"scale": 1.1}, "punch_in": {"scale": 1.25}, "close_up": {"scale": 1.6}}),
        Op("crop", "frame", "Crop the edges of a source (e.g. black bars).", CropParams, unique_by=("source",)),
        Op("reframe", "frame", "How footage is fitted when the output shape differs (e.g. a vertical Short from horizontal footage).",
           ReframeParams, unique_by=()),
        Op("color", "look", "Colour grade the whole video.", ColorParams, unique_by=(), presets={
            "neutral": {},
            "warm": {"warmth": 0.5, "saturation": 1.1, "contrast": 1.05},
            "cool": {"warmth": -0.5, "saturation": 0.95, "contrast": 1.05},
            "moody": {"contrast": 1.2, "saturation": 0.75, "brightness": -0.04, "warmth": -0.2, "vignette": 0.5},
            "vintage": {"warmth": 0.35, "saturation": 0.7, "contrast": 0.9, "fade": 0.4, "vignette": 0.3},
            "vibrant": {"saturation": 1.4, "contrast": 1.1},
            "cinematic": {"contrast": 1.15, "saturation": 0.9, "warmth": 0.15, "tint": -0.1, "vignette": 0.35},
            "bw": {"saturation": 0, "contrast": 1.15},
        }),
        Op("captions", "text", "Burn in captions from the transcript.", CaptionParams, unique_by=(), presets={
            "clean": {"words_per_line": 7, "lines": 2, "font_size": 0.045},
            "bold_yellow": {"words_per_line": 3, "font_size": 0.07, "color": "#FFE500", "outline": 0.12, "uppercase": True},
            "boxed": {"words_per_line": 5, "font_size": 0.05, "box": True, "outline": 0},
            "karaoke": {"words_per_line": 4, "font_size": 0.065, "highlight_color": "#FFE500", "outline": 0.1, "uppercase": True},
            "minimal": {"words_per_line": 8, "font_size": 0.038, "outline": 0.05},
        }),
        Op("text", "text", "Show a title, label or any text on screen.", TextParams, presets={
            "title": {"position": "center", "font_size": 0.1, "outline": 0.06},
            "lower_third": {"position": "lower_third", "font_size": 0.05, "box": True, "outline": 0},
            "label": {"position": "top_left", "font_size": 0.04, "box": True, "outline": 0},
            "end_card": {"position": "center", "font_size": 0.08, "duration": 4},
        }),
        Op("image", "overlay", "Overlay an image such as a logo or watermark.", ImageParams,
           presets={"watermark": {"position": "bottom_right", "width": 0.1, "opacity": 0.6}, "logo": {"position": "top_right", "width": 0.12}}),
        Op("broll", "overlay", "Cut away to another clip while the main audio continues.", BrollParams),
        Op("transition", "time", "Transitions between shots. Later transition steps override earlier ones at the same cut.", TransitionParams,
           presets={"dissolve": {"type": "fade", "duration": 0.5}, "dip_to_black": {"type": "fadeblack", "duration": 0.6},
                    "quick_wipe": {"type": "wipeleft", "duration": 0.3}}),
        Op("fade", "time", "Fade in at the start and out at the end of the video.", FadeParams, unique_by=()),
        Op("volume", "audio", "Change a source's volume.", VolumeParams, unique_by=("source",)),
        Op("clean_audio", "audio", "Reduce background noise and rumble.", CleanAudioParams, unique_by=("source",),
           presets={"light": {"denoise": 0.3}, "medium": {"denoise": 0.5}, "strong": {"denoise": 0.8}}),
        Op("music", "audio", "Add background music, lowered under speech.", MusicParams, unique_by=(),
           presets={"background": {"volume_db": -22}, "upbeat": {"volume_db": -16, "duck_db": 8}, "intro_only": {"loop": False}}),
        Op("loudness", "audio", "Set the final loudness. Render presets apply a sensible target if this step is absent.", LoudnessParams, unique_by=(),
           presets={"youtube": {"target_lufs": -14}, "podcast": {"target_lufs": -16}, "broadcast": {"target_lufs": -23, "true_peak": -2}, "off": {"target_lufs": None}}),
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
