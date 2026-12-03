"""Export the edit as a timeline for Premiere Pro, DaVinci Resolve or Final Cut Pro.

Uses OpenTimelineIO. Cuts, B-roll and music placement transfer; effects
rendered by FFmpeg (colour, captions, zoom, reframing, transitions...) do
not, and are listed so the user knows what to redo by hand. Captions are
also written as an SRT file the editor can import.
"""

from __future__ import annotations

from pathlib import Path

import opentimelineio as otio

from . import captions, media, stills, timeline
from .project import Project, ProjectError

FORMATS = {
    "fcpxml": ("fcpx_xml", ".fcpxml", "Final Cut Pro and DaVinci Resolve"),
    "premiere": ("fcp_xml", ".xml", "Premiere Pro (and Resolve) via Final Cut Pro 7 XML"),
    "otio": ("otio_json", ".otio", "OpenTimelineIO, for tools that read it"),
}
NOT_EXPORTED = {
    "color": "colour grade", "captions": "burned-in captions (an SRT file is exported instead)", "text": "text and titles",
    "image": "logo/image overlays", "zoom": "zooms", "reframe": "reframing to another shape", "crop": "crops",
    "transition": "transitions", "fade": "fades", "clean_audio": "audio clean-up", "volume": "volume changes",
    "loudness": "loudness normalisation", "speed": "speed changes (may import as plain clips)",
}


def _ref(path: str, duration: float, rate: float) -> otio.schema.ExternalReference:
    return otio.schema.ExternalReference(
        target_url=Path(path).resolve().as_uri(),
        available_range=otio.opentime.TimeRange(otio.opentime.RationalTime(0, rate), otio.opentime.RationalTime(round(duration * rate), rate)),
    )


def _rt(seconds: float, rate: float) -> otio.opentime.RationalTime:
    return otio.opentime.RationalTime(round(seconds * rate), rate)


def build(project: Project, version: int | None = None) -> tuple[otio.schema.Timeline, list[str]]:
    ver = project.load_version(version)
    tl = timeline.compile_version(project, ver)
    if not tl.segments:
        raise ProjectError("Nothing to export: every part of the footage has been cut.")
    rate = float(tl.fps)
    out = otio.schema.Timeline(name=f"{project.data.name} v{ver.version}")
    out.global_start_time = otio.opentime.RationalTime(0, rate)
    v1 = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    a1 = otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)
    for n, seg in enumerate(tl.segments, start=1):
        src = project.source(seg.source)
        rng = otio.opentime.TimeRange(_rt(seg.start, rate), _rt(seg.duration, rate))
        for track, has in ((v1, src.info.has_video), (a1, src.info.has_audio)):
            if not has:
                track.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(duration=_rt(seg.out_duration, rate))))
                continue
            clip = otio.schema.Clip(name=f"{Path(src.path).stem} {n}", media_reference=_ref(src.path, src.info.duration, rate), source_range=rng)
            if seg.speed != 1:
                clip.effects.append(otio.schema.LinearTimeWarp(time_scalar=seg.speed))
            track.append(clip)
    out.tracks.extend([v1, a1])

    def place(track: otio.schema.Track, at: float, path: str, start: float, dur: float) -> None:
        used = track.duration().to_seconds() if len(track) else 0.0
        if at > used:
            track.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(duration=_rt(at - used, rate))))
        # A still image has no length of its own; editors hold it for as long as it is used.
        avail = start + dur if stills.is_image(path) else media.inspect(path).duration
        track.append(otio.schema.Clip(name=Path(path).stem, media_reference=_ref(path, avail, rate),
                                      source_range=otio.opentime.TimeRange(_rt(start, rate), _rt(dur, rate))))

    brolls = sorted(
        ((at, b) for b in tl.effects.get("broll", [])
         if (at := tl.map_source_from(b["source"], b["at"], b["until"] if b.get("until") is not None else b["at"] + b["duration"])) is not None),
        key=lambda x: x[0],
    )
    if brolls:
        v2 = otio.schema.Track(name="V2 B-roll", kind=otio.schema.TrackKind.Video)
        for at, b in brolls:
            place(v2, at, b["path"], b["clip_start"], min(b["duration"], tl.duration - at))
        out.tracks.append(v2)
    music = tl.effects.get("music")
    if music:
        a2 = otio.schema.Track(name="A2 Music", kind=otio.schema.TrackKind.Audio)
        info = media.inspect(music["path"])
        dur = min(tl.duration - music["start"], info.duration - music["clip_start"])
        place(a2, music["start"], music["path"], music["clip_start"], dur)
        out.tracks.append(a2)

    dropped = sorted({NOT_EXPORTED[s.op] for s in ver.steps if s.enabled and s.op in NOT_EXPORTED})
    if music and music["loop"] and info.duration - music["clip_start"] < tl.duration - music["start"]:
        dropped.append("music looping (the music clip is placed once)")
    if music and music["duck"]:
        dropped.append("music ducking")
    if any(stills.is_image(b["path"]) for _, b in brolls):
        dropped.append("pan-and-zoom on photos (they are placed as still images)")
    return out, dropped


def export(project: Project, fmt: str = "fcpxml", version: int | None = None) -> str:
    if fmt not in FORMATS:
        raise ProjectError(f"format must be one of {', '.join(FORMATS)}")
    adapter, ext, for_whom = FORMATS[fmt]
    ver = project.load_version(version)
    tl_otio, dropped = build(project, ver.version)
    out_dir = project.root / "exports"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"v{ver.version:04d}-{fmt}{ext}"
    n = 2
    while out.exists():
        out = out_dir / f"v{ver.version:04d}-{fmt}-{n}{ext}"
        n += 1
    otio.adapters.write_to_file(tl_otio, str(out), adapter_name=adapter)
    otio.adapters.read_from_file(str(out), adapter_name=adapter)  # fails loudly if the file can't be read back

    lines = [f"Exported version {ver.version} for {for_whom}: {out}"]
    tl = timeline.compile_version(project, ver)
    if caps := tl.effects.get("captions"):
        srt = out.with_suffix(".srt")
        srt.write_text(captions.srt(project, tl, caps), encoding="utf-8")
        lines.append(f"Captions: {srt}")
    lines.append("Included: cuts" + (", B-roll" if tl.effects.get("broll") else "") + (", music" if tl.effects.get("music") else "") + ".")
    if dropped:
        lines.append("Not included (redo in the editor if needed): " + "; ".join(dropped) + ".")
    return "\n".join(lines)
