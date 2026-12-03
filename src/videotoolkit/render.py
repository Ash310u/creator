"""Render a recipe version to a video file.

The whole edit becomes one FFmpeg filter graph that reads the original
footage, so every output is encoded exactly once and tweaks never lose
quality. Loudness normalisation measures the mixed audio first (an
audio-only pass), then applies an exact correction in the final pass.
"""

from __future__ import annotations

import json
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from . import captions, faces, ffmpeg, media, ops, stills, timeline
from .project import Project, ProjectError

FADE = 0.012  # seconds of audio fade at every cut, to avoid clicks
LIMITER_HEADROOM = 1.5  # dB below the true-peak target, for inter-sample and AAC overshoot


@dataclass(frozen=True)
class Preset:
    name: str
    summary: str
    aspect: str  # "source" or "W:H"
    size: tuple[int, int] | None  # box to fit within (source aspect), or exact size; None = source size
    crf: int
    x264_preset: str
    audio_bitrate: str
    loudness: float | None  # LUFS target, unless the recipe has a loudness step
    max_duration: float | None = None

    @property
    def vertical(self) -> bool:
        return self.aspect != "source" and self.size is not None and self.size[1] > self.size[0]


PRESETS: dict[str, Preset] = {
    p.name: p
    for p in [
        Preset("preview", "Fast low-resolution check of the edit (up to 480p).", "source", (854, 480), 30, "veryfast", "96k", -14),
        Preset("preview_vertical", "Fast low-resolution check of a vertical edit (540x960).", "9:16", (540, 960), 30, "veryfast", "96k", -14),
        Preset("youtube_1080p", "YouTube upload, up to 1920x1080, high quality, -14 LUFS.", "source", (1920, 1080), 18, "medium", "192k", -14),
        Preset("youtube_4k", "YouTube upload, up to 3840x2160.", "source", (3840, 2160), 18, "medium", "192k", -14),
        Preset("shorts", "Vertical 1080x1920 for YouTube Shorts, Instagram Reels and TikTok, -14 LUFS.", "9:16", (1080, 1920), 19, "medium", "192k", -14, 180),
        Preset("square", "Square 1080x1080.", "1:1", (1080, 1080), 19, "medium", "192k", -14),
        Preset("portrait_4x5", "Portrait 1080x1350 for Instagram and Facebook feeds.", "4:5", (1080, 1350), 19, "medium", "192k", -14),
        Preset("master", "Source resolution, very high quality, no loudness change; for archiving or further editing.", "source", None, 14, "slow", "320k", None),
    ]
}

ENCODERS = ["auto", "cpu", "gpu"]


class RenderResult(BaseModel):
    path: str
    preset: str
    version: int
    duration: float
    size_mb: float
    width: int
    height: int
    encoder: str
    seconds_taken: float
    loudness_target: float | None = None
    note: str | None = None
    warnings: list[str]

    def summary(self) -> str:
        size = f"{self.width}x{self.height}" + (f" ({self.note})" if self.note else "")
        text = (
            f"Rendered version {self.version} with preset '{self.preset}': {self.path}\n"
            f"Resolution {size}. {self.duration:.2f}s, {self.size_mb:.1f} MB, "
            f"encoder {self.encoder}, took {self.seconds_taken:.1f}s"
        )
        if self.loudness_target is not None:
            text += f", loudness normalised to {self.loudness_target:g} LUFS"
        if self.warnings:
            text += "\nWarnings:\n" + "\n".join(f"- {w}" for w in self.warnings)
        return text


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def canvas_size(project: Project, preset: Preset) -> tuple[int, int]:
    if preset.aspect != "source":
        assert preset.size
        return preset.size
    for src in project.data.sources.values():
        if src.info.has_video and src.info.display_size:
            w, h = src.info.display_size
            break
    else:
        w, h = 1280, 720
    scale = 1.0
    if preset.size:
        # Fit within the box in either orientation, so vertical footage isn't squashed.
        bw, bh = preset.size if w >= h else (preset.size[1], preset.size[0])
        scale = min(1.0, bw / w, bh / h)
    return _even(w * scale), _even(h * scale)


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while (candidate := path.with_name(f"{path.stem}-{n}{path.suffix}")).exists():
        n += 1
    return candidate


def _q(path: str | Path) -> str:
    """Quote a file path for use inside a filter graph."""
    return "'" + str(path).replace("\\", "/").replace("'", "'\\''") + "'"


def _atempo(speed: float) -> str:
    parts = []
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    parts.append(f"atempo={speed:.6f}")
    return ",".join(parts)


class Graph:
    def __init__(self) -> None:
        self.inputs: list[list[str]] = []
        self.lines: list[str] = []
        self.count = 0

    def input(self, path: str, *before: str) -> int:
        self.inputs.append([*before, "-i", path])
        return len(self.inputs) - 1

    def label(self, prefix: str) -> str:
        self.count += 1
        return f"{prefix}{self.count}"

    def add(self, line: str) -> None:
        self.lines.append(line)


@dataclass
class Plan:
    """Everything one render needs, computed once."""

    project: Project
    tl: timeline.Timeline
    preset: Preset
    canvas: tuple[int, int]
    workdir: Path
    loudness: float | None
    true_peak: float
    warnings: list[str]

    @property
    def fps_text(self) -> str:
        return f"{self.tl.fps.numerator}/{self.tl.fps.denominator}"


# ---- video -------------------------------------------------------------------------------


def _fit_video(plan: Plan, sid: str, chain_in: str, out_label: str, g: Graph) -> None:
    """Static crop, then fit the source into the canvas (reframing if the shape differs)."""
    info = plan.project.source(sid).info
    cw, ch = plan.canvas
    dw, dh = info.display_size or (cw, ch)
    crop = plan.tl.effects.get("crop", {}).get(sid)
    filters = [f"fps={plan.fps_text}"]
    w0, h0 = dw, dh
    if crop:
        x0, y0 = round(dw * crop["left"]), round(dh * crop["top"])
        w0 = _even(dw * (1 - crop["left"] - crop["right"]))
        h0 = _even(dh * (1 - crop["top"] - crop["bottom"]))
        filters.append(f"crop={w0}:{h0}:{x0}:{y0}")

    src_aspect, canvas_aspect = w0 / h0, cw / ch
    rf = plan.tl.effects.get("reframe") or ops.ReframeParams().model_dump()
    tail = f"setsar=1,format=yuv420p[{out_label}]"
    if abs(src_aspect - canvas_aspect) / canvas_aspect < 0.01:
        g.add(f"{chain_in}{','.join(filters)},scale={cw}:{ch},{tail}")
        return

    mode = rf["mode"]
    if mode == "pad":
        g.add(f"{chain_in}{','.join(filters)},scale={cw}:{ch}:force_original_aspect_ratio=decrease,"
              f"pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2:color=black,{tail}")
        return
    if mode == "blur":
        bg, fg, bgb, fgs = (g.label("bg"), g.label("fg"), g.label("bgb"), g.label("fgs"))
        g.add(f"{chain_in}{','.join(filters)},split[{bg}][{fg}]")
        g.add(f"[{bg}]scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch},gblur=sigma=30,eq=brightness=-0.08[{bgb}]")
        g.add(f"[{fg}]scale={cw}:{ch}:force_original_aspect_ratio=decrease[{fgs}]")
        g.add(f"[{bgb}][{fgs}]overlay=(W-w)/2:(H-h)/2,{tail}")
        return

    # Crop modes: a window of the canvas shape, moved to follow the face.
    zoom = rf["zoom"]
    if src_aspect > canvas_aspect:
        crop_h = _even(h0 / zoom)
        crop_w = min(w0, _even(crop_h * canvas_aspect))
    else:
        crop_w = _even(w0 / zoom)
        crop_h = min(h0, _even(crop_w / canvas_aspect))
    y = round((h0 - crop_h) * 0.4)
    max_x = w0 - crop_w

    def px(cx: float) -> int:
        offset = rf["offset_x"] * max_x / 2
        return int(min(max_x, max(0, round(cx * w0 - crop_w / 2 + offset))))

    path: list[tuple[float, float]] = [(0.0, 0.5)]
    if mode == "face" and max_x > 0:
        points = faces.track(plan.project, sid)
        if crop:  # face positions are relative to the full frame
            points = [[t, (x * dw - round(dw * crop["left"])) / w0, yy, hh] for t, x, yy, hh in points]
        if points:
            step = 2 / float(plan.tl.fps)
            path = faces.smooth_path(points, info.duration, rf["smoothing"], step)
        else:
            plan.warnings.append(f"No face found in source {sid}, so the vertical crop is centred.")
    name = f"crop@rf{sid}"
    if len(path) > 1:
        cmd_file = plan.workdir / f"reframe-{sid}.cmd"
        cmd_file.write_text("\n".join(f"{t:.3f} {name} x {px(cx)};" for t, cx in path))
        filters.append(f"sendcmd=f={_q(cmd_file)}")
    filters.append(f"{name}=w={crop_w}:h={crop_h}:x={px(path[0][1])}:y={y}")
    g.add(f"{chain_in}{','.join(filters)},scale={cw}:{ch},{tail}")


def _color_filters(p: dict[str, Any] | None, workdir: Path, g: Graph, inp: str, out: str) -> None:
    if not p:
        g.add(f"[{inp}]null[{out}]")
        return
    k = p["intensity"]

    def lerp(value: float, neutral: float) -> float:
        return neutral + (value - neutral) * k

    f = [f"eq=brightness={lerp(p['brightness'], 0):.4f}:contrast={lerp(p['contrast'], 1):.4f}:saturation={lerp(p['saturation'], 1):.4f}"]
    warmth = lerp(p["warmth"], 0)
    if abs(warmth) > 1e-3:
        f.append(f"colortemperature=temperature={6500 - 2500 * warmth:.0f}")  # lower = warmer
    tint = lerp(p["tint"], 0)
    if abs(tint) > 1e-3:
        f.append(f"colorbalance=gm={-0.15 * tint:.4f}:rm={0.05 * tint:.4f}:bm={0.05 * tint:.4f}")
    fade = lerp(p["fade"], 0)
    if fade > 1e-3:
        f.append(f"curves=all='0/{0.12 * fade:.4f} 1/{1 - 0.04 * fade:.4f}'")
    vig = lerp(p["vignette"], 0)
    if vig > 1e-3:
        f.append(f"vignette=angle={0.25 + 0.5 * vig:.4f}")
    chain = ",".join(f)
    if p["lut"]:
        lut_k = p["lut_intensity"] * k
        if lut_k >= 0.999:
            chain += f",lut3d=file={_q(p['lut'])}:interp=tetrahedral"
        elif lut_k > 1e-3:
            a, b, c = g.label("cl"), g.label("cl"), g.label("cl")
            g.add(f"[{inp}]{chain},split[{a}][{b}]")
            g.add(f"[{b}]lut3d=file={_q(p['lut'])}:interp=tetrahedral[{c}]")
            g.add(f"[{a}][{c}]blend=all_expr='A*(1-{lut_k:.4f})+B*{lut_k:.4f}'[{out}]")
            return
    g.add(f"[{inp}]{chain}[{out}]")


_POS = {
    "top_left": ("{m}", "{m}"), "top_right": ("W-w-{m}", "{m}"), "bottom_left": ("{m}", "H-h-{m}"),
    "bottom_right": ("W-w-{m}", "H-h-{m}"), "center": ("(W-w)/2", "(H-h)/2"),
}


# ---- graph ---------------------------------------------------------------------------------


def build_graph(plan: Plan, audio_only: bool = False, measured: dict[str, Any] | None = None) -> tuple[Graph, str | None, str]:
    """Build the filter graph. Returns (graph, video output label or None, audio output label)."""
    project, tl = plan.project, plan.tl
    if not tl.segments:
        raise ProjectError("Nothing to render: every part of the footage has been cut.")
    g = Graph()
    cw, ch = plan.canvas
    used = list(dict.fromkeys(s.source for s in tl.segments))
    index = {sid: g.input(project.source(sid).path) for sid in used}
    count = {sid: sum(1 for s in tl.segments if s.source == sid) for sid in used}
    clean = tl.effects.get("clean_audio", {})
    volume = tl.effects.get("volume", {})

    for sid in used:
        info = project.source(sid).info
        i, n = index[sid], count[sid]
        if info.has_video and not audio_only:
            fitted = g.label("fit")
            _fit_video(plan, sid, f"[{i}:v:0]", fitted, g)
            g.add(f"[{fitted}]split={n}" + "".join(f"[v{sid}_{k}]" for k in range(n)))
        if info.has_audio:
            af = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
            c = clean.get(sid) or clean.get("all")
            if c:
                if c["highpass"] > 0:
                    af.append(f"highpass=f={c['highpass']:.0f}")
                if c["denoise"] > 0:
                    af.append(f"afftdn=nr={6 + 24 * c['denoise']:.1f}:nf=-45")
            if (v := volume.get(sid)) and v["gain_db"]:
                af.append(f"volume={v['gain_db']:.2f}dB")
            g.add(f"[{i}:a:0]{','.join(af)},asplit={n}" + "".join(f"[a{sid}_{k}]" for k in range(n)))

    seen = dict.fromkeys(used, 0)
    seg_v, seg_a = [], []
    for j, seg in enumerate(tl.segments):
        info = project.source(seg.source).info
        k = seen[seg.source]
        seen[seg.source] += 1
        out_dur = seg.out_duration
        if not audio_only:
            if info.has_video:
                vf = [f"trim=start={seg.start:.6f}:end={seg.end:.6f}", "setpts=PTS-STARTPTS"]
                if seg.speed != 1:
                    vf += [f"setpts=PTS/{seg.speed:.6f}", f"fps={plan.fps_text}"]
                if seg.zoom:
                    s, x, y = seg.zoom
                    vf += [f"crop=iw/{s:.4f}:ih/{s:.4f}:(iw-iw/{s:.4f})*{x:.4f}:(ih-ih/{s:.4f})*{y:.4f}", f"scale={cw}:{ch}", "setsar=1"]
                g.add(f"[v{seg.source}_{k}]{','.join(vf)}[sv{j}]")
            else:
                g.add(f"color=c=black:s={cw}x{ch}:r={plan.fps_text}:d={out_dur:.6f},format=yuv420p,setsar=1[sv{j}]")
            seg_v.append(f"sv{j}")
        if info.has_audio:
            af = [f"atrim=start={seg.start:.6f}:end={seg.end:.6f}", "asetpts=PTS-STARTPTS"]
            if seg.speed != 1:
                af.append(_atempo(seg.speed))
            fade = min(FADE, out_dur / 4)
            if j > 0 and not seg.joined and j not in tl.transitions:
                af.append(f"afade=t=in:d={fade:.4f}")
            nxt = tl.segments[j + 1] if j + 1 < len(tl.segments) else None
            if nxt and not nxt.joined and (j + 1) not in tl.transitions:
                af.append(f"afade=t=out:st={max(0.0, out_dur - fade):.6f}:d={fade:.4f}")
            af.append(f"atrim=duration={out_dur:.6f}")  # exact length after tempo change
            g.add(f"[a{seg.source}_{k}]{','.join(af)}[sa{j}]")
        else:
            g.add(f"anullsrc=r=48000:cl=stereo,atrim=duration={out_dur:.6f},aformat=sample_fmts=fltp[sa{j}]")
        seg_a.append(f"sa{j}")

    # Join: concatenate runs of segments, and cross-fade between runs where there is a transition.
    starts = [0] + sorted(tl.transitions)
    runs = [list(range(a, b)) for a, b in zip(starts, starts[1:] + [len(tl.segments)], strict=False)]
    run_v, run_a = [], []
    for r in runs:
        lv, la = g.label("rv"), g.label("ra")
        if not audio_only:
            g.add("".join(f"[{seg_v[j]}][{seg_a[j]}]" for j in r) + f"concat=n={len(r)}:v=1:a=1[{lv}x][{la}]")
            g.add(f"[{lv}x]settb=AVTB,fps={plan.fps_text}[{lv}]")
        else:
            g.add("".join(f"[{seg_a[j]}]" for j in r) + f"concat=n={len(r)}:v=0:a=1[{la}]")
        run_v.append(lv)
        run_a.append(la)
    cur_v, cur_a = run_v[0], run_a[0]
    acc = sum(tl.segments[j].out_duration for j in runs[0])
    for r, lv, la in zip(runs[1:], run_v[1:], run_a[1:], strict=True):
        t = tl.transitions[r[0]]
        nv, na = g.label("xv"), g.label("xa")
        if not audio_only:
            g.add(f"[{cur_v}][{lv}]xfade=transition={t.type}:duration={t.duration:.6f}:offset={acc - t.duration:.6f}[{nv}]")
        g.add(f"[{cur_a}][{la}]acrossfade=d={t.duration:.6f}:c1=tri:c2=tri[{na}]")
        acc += sum(tl.segments[j].out_duration for j in r) - t.duration
        cur_v, cur_a = nv, na

    total = tl.duration
    fade = tl.effects.get("fade")
    vout = None
    if not audio_only:
        graded = g.label("col")
        _color_filters(tl.effects.get("color"), plan.workdir, g, cur_v, graded)
        cur_v = graded
        for b in tl.effects.get("broll", []):
            window = b["until"] if b.get("until") is not None else b["at"] + b["duration"]
            at = tl.map_source_from(b["source"], b["at"], window)
            if at is None:
                plan.warnings.append(f"B-roll {Path(b['path']).name} is attached to {b['source']} {b['at']:.2f}s, which was cut (with everything up to its end); skipped.")
                continue
            dur = b["duration"]
            if b.get("until") is not None:
                end = tl.map_source_until(b["source"], b["until"])
                if end is not None and end > at:
                    dur = end - at + b.get("fade", 0)  # overlap the next clip by the fade, for a cross-dissolve
                else:
                    plan.warnings.append(f"B-roll {Path(b['path']).name}: nothing of its source is kept before 'until', so it uses duration {dur:g}s.")
            dur = min(dur, total - at)
            if stills.is_image(b["path"]):
                fx, fy = b.get("focus_x"), b.get("focus_y")
                clip = stills.make_clip(project, b["path"], (cw, ch), dur + 0.5, float(plan.tl.fps),
                                        b.get("motion", "auto"), b.get("motion_amount", 0.15), b.get("focus", "face"),
                                        (fx if fx is not None else 0.5, fy if fy is not None else 0.5)
                                        if fx is not None or fy is not None else None)
                bi = g.input(str(clip))
            else:
                bi = g.input(b["path"], "-ss", f"{b['clip_start']:.3f}", "-t", f"{dur + 0.5:.3f}")
            fit = (f"scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch}" if b["fit"] == "crop"
                   else f"scale={cw}:{ch}:force_original_aspect_ratio=decrease,pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2")
            bl, nv = g.label("br"), g.label("bo")
            fades = ""
            if b.get("fade", 0) > 0:
                f = min(b["fade"], dur / 2)
                fades = (f",format=yuva420p,fade=t=in:st={at:.6f}:d={f:.3f}:alpha=1"
                         f",fade=t=out:st={at + dur - f:.6f}:d={f:.3f}:alpha=1")
            g.add(f"[{bi}:v:0]fps={plan.fps_text},{fit},setsar=1,format=yuv420p,trim=duration={dur:.6f},"
                  f"setpts=PTS-STARTPTS+{at:.6f}/TB{fades}[{bl}]")
            g.add(f"[{cur_v}][{bl}]overlay=eof_action=pass:enable='between(t,{at:.6f},{at + dur:.6f})'[{nv}]")
            cur_v = nv
        for im in tl.effects.get("image", []):
            ii = g.input(im["path"])
            m = round(im["margin"] * cw)
            x, y = (p.format(m=m) for p in _POS[im["position"]])
            il, nv = g.label("im"), g.label("io")
            g.add(f"[{ii}:v:0]scale={_even(im['width'] * cw)}:-2,format=rgba,colorchannelmixer=aa={im['opacity']:.3f}[{il}]")
            end = im["end"] if im["end"] is not None else total + 1
            g.add(f"[{cur_v}][{il}]overlay={x}:{y}:enable='between(t,{im['start']:.6f},{end:.6f})'[{nv}]")
            cur_v = nv
        ass, ass_warnings = captions.build(project, tl, plan.canvas)
        plan.warnings.extend(ass_warnings)
        post = []
        if ass:
            ass_file = plan.workdir / "text.ass"
            ass_file.write_text(ass, encoding="utf-8")
            post.append(f"ass=filename={_q(ass_file)}")
        if fade and fade["fade_in"] > 0:
            post.append(f"fade=t=in:st=0:d={min(fade['fade_in'], total / 2):.3f}")
        if fade and fade["fade_out"] > 0:
            d = min(fade["fade_out"], total / 2)
            post.append(f"fade=t=out:st={total - d:.6f}:d={d:.3f}")
        post.append("format=yuv420p")
        vout = "vout"
        g.add(f"[{cur_v}]{','.join(post)}[{vout}]")

    music = tl.effects.get("music")
    if music and music["start"] < total:
        mdur = total - music["start"]
        before = ["-stream_loop", "-1"] if music["loop"] else []
        mi = g.input(music["path"], *before, "-ss", f"{music['clip_start']:.3f}")
        ml = g.label("mus")
        mf = ["aresample=48000", "aformat=sample_fmts=fltp:channel_layouts=stereo", f"atrim=duration={mdur:.6f}",
              "asetpts=PTS-STARTPTS", f"volume={music['volume_db']:.2f}dB"]
        if music["fade_in"] > 0:
            mf.append(f"afade=t=in:d={min(music['fade_in'], mdur / 2):.3f}")
        if music["fade_out"] > 0:
            d = min(music["fade_out"], mdur / 2)
            mf.append(f"afade=t=out:st={mdur - d:.6f}:d={d:.3f}")
        if music["start"] > 0:
            ms = round(music["start"] * 1000)
            mf.append(f"adelay={ms}|{ms}")
        g.add(f"[{mi}:a:0]{','.join(mf)}[{ml}]")
        mixed = g.label("mix")
        if music["duck"]:
            voice, side, ducked = g.label("vo"), g.label("sc"), g.label("dk")
            ratio = min(20.0, 2 + music["duck_db"] / 2)
            g.add(f"[{cur_a}]asplit=2[{voice}][{side}]")
            g.add(f"[{ml}][{side}]sidechaincompress=threshold=0.02:ratio={ratio:.2f}:attack=20:release=500[{ducked}]")
            g.add(f"[{voice}][{ducked}]amix=inputs=2:duration=first:normalize=0[{mixed}]")
        else:
            g.add(f"[{cur_a}][{ml}]amix=inputs=2:duration=first:normalize=0[{mixed}]")
        cur_a = mixed

    af = []
    if plan.loudness is not None:
        base = f"loudnorm=I={plan.loudness:g}:TP={plan.true_peak:g}:LRA=11"
        if measured is None:
            af.append(base + ":print_format=json")
        else:
            af.append(f"{base}:measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
                      f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
                      f":offset={measured['target_offset']}:linear=true")
        af.append("aresample=48000")
        # loudnorm's linear mode doesn't limit peaks, and AAC encoding adds ~1 dB of overshoot,
        # so a limiter with headroom keeps the encoded true peak under the target.
        limit = 10 ** ((plan.true_peak - LIMITER_HEADROOM) / 20)
        af.append(f"alimiter=limit={limit:.5f}:attack=1:release=50:level=false:latency=1")
    if fade and fade["fade_in"] > 0:
        af.append(f"afade=t=in:d={min(fade['fade_in'], total / 2):.3f}")
    if fade and fade["fade_out"] > 0:
        d = min(fade["fade_out"], total / 2)
        af.append(f"afade=t=out:st={total - d:.6f}:d={d:.3f}")
    af.append(f"atrim=duration={total:.6f}")
    g.add(f"[{cur_a}]{','.join(af)}[aout]")
    return g, vout, "aout"


def _measure_loudness(plan: Plan) -> dict[str, Any]:
    g, _, aout = build_graph(plan, audio_only=True)
    script = plan.workdir / "measure.txt"
    script.write_text(";\n".join(g.lines))
    args = [a for inp in g.inputs for a in inp] + ["-/filter_complex", str(script), "-map", f"[{aout}]", "-f", "null", "-"]
    err = ffmpeg.run(args).stderr
    return json.loads(err[err.rindex("{"): err.rindex("}") + 1])


def choose_encoder(requested: str) -> str:
    if requested not in ENCODERS:
        raise ProjectError(f"Unknown encoder '{requested}'. Choose one of: {', '.join(ENCODERS)}")
    if requested == "gpu" and not ffmpeg.gpu_h264_works():
        raise ProjectError("GPU encoding (NVENC) is not available on this machine. Use encoder 'cpu' or 'auto'.")
    if requested == "auto":
        return "gpu" if ffmpeg.gpu_h264_works() else "cpu"
    return requested


def make_plan(project: Project, preset: Preset, version: int | None, workdir: Path) -> Plan:
    tl = timeline.compile_version(project, project.load_version(version))
    loud = tl.effects.get("loudness")
    target = loud["target_lufs"] if loud else preset.loudness
    peak = loud["true_peak"] if loud else -1.0
    plan = Plan(project, tl, preset, canvas_size(project, preset), workdir, target, peak, list(tl.warnings))
    if preset.max_duration and tl.duration > preset.max_duration:
        plan.warnings.append(f"The video is {tl.duration:.0f}s; '{preset.name}' platforms usually limit length to {preset.max_duration:.0f}s.")
    return plan


def render(
    project: Project,
    preset_name: str = "preview",
    version: int | None = None,
    encoder: str = "auto",
    progress: Callable[[float], None] | None = None,
) -> RenderResult:
    if preset_name not in PRESETS:
        raise ProjectError(f"Unknown preset '{preset_name}'. Presets: {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    changed = project.changed_sources()
    if changed:
        raise ProjectError(f"Source file(s) {', '.join(changed)} changed or went missing since the project was created.")
    enc = choose_encoder(encoder)
    ver = project.load_version(version)
    out = _unique(project.renders_dir() / f"v{ver.version:04d}-{preset.name}.mp4")

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="vtk-") as tmp:
        plan = make_plan(project, preset, ver.version, Path(tmp))
        measured = None
        if plan.loudness is not None:
            measured = _measure_loudness(plan)
            if progress:
                progress(0.1)
            if float(measured["input_i"]) < -69:  # silent: nothing to normalise
                plan.loudness, measured = None, None
        g, vout, aout = build_graph(plan, measured=measured)
        script = Path(tmp) / "graph.txt"
        script.write_text(";\n".join(g.lines))
        args = [a for inp in g.inputs for a in inp] + ["-/filter_complex", str(script), "-map", f"[{vout}]", "-map", f"[{aout}]"]
        if enc == "gpu":
            args += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(preset.crf + 1), "-b:v", "0"]
        else:
            args += ["-c:v", "libx264", "-preset", preset.x264_preset, "-crf", str(preset.crf)]
        args += ["-pix_fmt", "yuv420p", "-r", plan.fps_text, "-c:a", "aac", "-b:a", preset.audio_bitrate, "-ar", "48000",
                 "-movflags", "+faststart", "-n", str(out)]
        base = 0.1 if measured else 0.0

        def report(f: float) -> None:
            if progress:
                progress(base + (1 - base) * f)

        try:
            ffmpeg.run_with_progress(args, plan.tl.duration, report)
        except BaseException:
            out.unlink(missing_ok=True)  # never leave a half-written render behind
            raise

    info = media.inspect(out)
    warnings = plan.warnings + sync_warnings(out, plan.tl.fps)
    w, h = info.display_size or (0, 0)
    return RenderResult(
        path=str(out), preset=preset.name, version=ver.version, duration=round(info.duration, 3),
        size_mb=round(info.size_bytes / 1e6, 2), width=w, height=h, encoder=enc,
        seconds_taken=round(time.time() - started, 1), loudness_target=plan.loudness, warnings=warnings,
        note=_size_note(preset, plan.canvas),
    )


def _size_note(preset: Preset, canvas: tuple[int, int]) -> str | None:
    if preset.aspect == "source" and preset.size and max(canvas) < max(preset.size):
        return f"the footage's own resolution: presets never enlarge, so this is not {preset.size[0]}x{preset.size[1]}"
    return None


def sync_warnings(path: Path, fps: Fraction) -> list[str]:
    """Warn if the audio and video streams differ in length by more than a frame."""
    data = ffmpeg.probe(path)
    durs = {s["codec_type"]: float(s.get("duration") or 0) for s in data.get("streams", [])}
    if "video" in durs and "audio" in durs:
        diff = abs(durs["video"] - durs["audio"])
        if diff > 1.5 / float(fps) + 0.03:  # AAC adds up to ~21 ms of padding
            return [f"Audio and video lengths differ by {diff * 1000:.0f} ms."]
    return []

