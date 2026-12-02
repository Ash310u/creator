# Claude Video Toolkit: final plan

Version 3, 2 Dec 2026. **Scope: the editor only.** Replaces versions 1 and 2. Based on `Claude_Video_Editing_Plugin_Plan.pdf` and the decisions in our chat. No code exists yet.

---

## 1. Goal

> **Build a Claude Code plugin that lets Claude edit video by calling tools that have adjustable settings. It has no user interface of its own: the user talks to Claude, Claude uses the tools, and any result can be adjusted by changing a setting.**

### Done when

Every item below must pass, tested on real footage:

1. **Installs as one plugin** in Claude Code. A setup check reports any missing requirement, such as FFmpeg or Node.
2. **Covers PDF tools 1–12** (the editor), as mapped in section 4.
3. **Every tool can explain itself.** Claude can ask for a tool's options, their ranges and defaults, and get an answer it can use.
4. **Any change can be tweaked and undone.** "Less moody" changes one number, re-renders from the original footage, and doesn't stack edits on an already-edited file.
5. **Original footage is never changed.**
6. **End-to-end test:** a request like *"cut the pauses and retakes from this raw clip, add captions, give it a warm look, and export a YouTube version and a vertical Short"* produces both files. Speech stays in sync and no words are cut off. Loudness meets the export preset.
7. **Style test:** "make it look like this reference video" produces a saved style. Applying that style to the user's own footage changes the pacing, colour, captions and loudness to match.
8. **Compact results:** tool results return short summaries and small contact sheets, not raw data, so a one-hour video doesn't use up the user's Claude limits.

### Not part of this goal

- **Voice cloning, avatars, lip sync, dubbing and consent (PDF tools 13–16)**
- Any app, editor screen or chatbot
- A desktop app
- Payments, licence keys and hosted GPU servers
- Stock music or B-roll libraries; users supply their own

The design leaves room for all of these later.

---

## 2. Decisions so far

| Decision | Choice |
|---|---|
| Product | A **Claude Code plugin**: a set of tools plus instructions. No UI. |
| How users customise | They ask Claude, which changes **settings** (numbers or named options). Tools can list their options. |
| Reuse free tools | Yes. Use existing open-source tools underneath where possible. |
| Editing runs on | The user's computer. A CPU is enough; an NVIDIA GPU speeds up encoding. |
| Voice, avatar and lip sync | **Not in this build.** Later, your existing GPU tool plugs into a reserved `likeness` slot. You will handle consent and data storage then. |
| Paid model and hosting | Later |

---

## 3. Architecture

```text
User ──talks to──► Claude Code
                      │
            ┌─────────▼──────────────────────────────────────┐
            │  PLUGIN  (one install)                         │
            │  • Skills: how to edit well; how to use tools  │
            │  • MCP config: starts the tool server          │
            └─────────┬──────────────────────────────────────┘
                      │ tool calls with settings
            ┌─────────▼──────────────────────────────────────┐
            │  TOOL SERVER  (local MCP, Python)              │
            │                                                │
            │  Edit recipe ◄── every change is a setting     │
            │  (project file)  in this file, saved as a      │
            │                  new version                   │
            │                                                │
            │  Analyse ─ Edit ─ Style ─ Render ─ Check ─ Export
            └───────┬──────────────────────────┬─────────────┘
                    │                          ┆ later: HTTP
     Free tools underneath:          ┌ ─ ─ ─ ─ ─▼─ ─ ─ ─ ─ ─ ─ ─ ┐
     FFmpeg, faster-whisper,           LIKENESS SERVICE (later)
     PySceneDetect, librosa,         │ your GPU tool: voice,     │
     MediaPipe, HyperFrames,           avatar, lip sync
     OpenTimelineIO, Kinocut         └ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┘
```

### The edit recipe

This is the key design choice. Each project has a small file listing the source clips and every step with its settings:

```yaml
sources: [raw/take1.mp4]
version: 7
steps:
  - cut: {remove: silences, min_gap: 0.4}
  - cut: {remove: retakes}
  - color: {mood: warm, intensity: 0.6}
  - captions: {style: bold-yellow, words_per_line: 3}
  - audio: {loudness: -14, music: music/bed.mp3, duck: 0.3}
outputs: [youtube_1080p, shorts_vertical]
```

- Tools **change the recipe**. Rendering **reads the original footage**.
- Every change saves a new version, so you can go back to any version.
- Each final file is encoded once, from the original footage, so tweaks don't lose quality.
- The same recipe can export an OpenTimelineIO timeline for Premiere or Resolve.

Kinocut makes a new video file at each step, so it can't do this. Use it, or FFmpeg directly, **as the renderer behind the recipe**.

---

## 4. Coverage of the PDF

### The 16 tools

| # | PDF tool | Runs | Done by | Who builds it |
|---|---|---|---|---|
| 1 | Inspect video | Local | ffprobe | Free tool |
| 2 | Frame sampling and contact sheets | Local | FFmpeg | Free tool |
| 3 | Scene and cut detection | Local | PySceneDetect | Free tool |
| 4 | Transcription with word times | Local | faster-whisper | Free tool |
| 5 | Silence, loudness and beats | Local | FFmpeg, librosa | Free tool |
| 6 | Trim, split, join, speed, crop, zoom, vertical | Local | FFmpeg; MediaPipe for face tracking | Free tool + recipe |
| 7 | Text, captions, logos, B-roll, transitions | Local | FFmpeg ASS subtitles and overlays; HyperFrames | Free tool + your caption styles |
| 8 | Music, ducking, normalising, cleanup | Local | FFmpeg | Free tool |
| 9 | Colour, LUTs and moods | Local | FFmpeg `lut3d`, `eq` | Free tool + **your mood presets** |
| 10 | Style analyser | Local + Claude | Tools 1–5 measure; Claude reads frames | **You build** |
| 11 | Export presets | Local | FFmpeg | Free tool + your presets |
| 12 | Thumbnails | Local + Claude | FFmpeg frames; sharpness and face scoring; Claude picks | Mostly free tools |
| 13–16 | Voice, avatar, lip sync, consent | — | **Later**, see section 8 | — |

### The 7 open questions

| # | Question | Answer |
|---|---|---|
| 1 | Timeline format | Your own recipe internally, exported as OpenTimelineIO |
| 2 | Preview loop | No UI. Claude can make a small preview render and check its frames and audio levels before the full render. |
| 3 | Motion graphics | HyperFrames (Apache-2.0, no per-render fees). Avoid bundling Remotion: its licence is free only for teams of up to 3, and customers who receive the Remotion project need their own licence. |
| 4 | Face tracking | **OpenCV YuNet** (MIT), chosen during phase 2 instead of MediaPipe, which installs a second, conflicting OpenCV package. Avoid Ultralytics YOLO, which is AGPL. |
| 5 | Audio cleanup | FFmpeg `afftdn` first; a model-based cleaner later, after a licence check |
| 6 | Asset library | Out of scope; users supply their own files |
| 7 | Avatar engine | Later: your own GPU tool |

---

## 5. Tools Claude sees

Claude sees about 14 tools in this build. Each editing kind is an **operation** with named settings, not a separate tool, so Claude isn't flooded with choices.

| Tool | Purpose |
|---|---|
| `setup_check` | Report missing requirements and how to fix them |
| `project_open` | Create or open a project from footage files |
| `analyze` | Inspect, transcribe, detect scenes, silence, loudness and beats (cached) |
| `search` | Find words, scenes, silences and faces in the analysis |
| `frames` | Return frames or a contact sheet for Claude to look at |
| `list_options` | List every operation, or one operation's settings, ranges, defaults and presets |
| `edit` | Add, change or remove recipe steps (cut, speed, crop, captions, colour, audio, overlay…) |
| `history` | List versions or restore one |
| `style_analyze` / `style_apply` | Create a style from a reference video, or apply a saved style |
| `render` | Render a preview or final output to a preset; long jobs report progress |
| `check` | Check sync, cut-off words, loudness, black frames and caption safe areas |
| `export_timeline` | Export to OpenTimelineIO, FCPXML or Premiere XML |
| `thumbnail` | Score frames and export thumbnail images |

### How Claude sees a video

Claude never looks at every frame. Two layers:

1. **Local detection on every frame, without AI:** FFmpeg `scdet`/scene score and PySceneDetect find cuts. PySceneDetect `ThresholdDetector` finds fades. **TransNetV2** (MIT code; check its weights licence first) finds dissolves and wipes. FFmpeg `blackdetect`, `freezedetect` and `mpdecimate` find black, frozen and duplicate frames. The result is a shot list with timestamps.
2. **Claude sees chosen frames in contact sheets** of about 16 frames labelled with timestamps:
   - one representative frame per shot, chosen by FFmpeg's `thumbnail` filter
   - plus one frame every **30 seconds** (adjustable) inside long shots
   - plus, on request, dense frames around a specific moment, for example several per second around one cut

Sampling is by **time, not frame count**, so 30 fps, 60 fps and variable-frame-rate phone video behave the same. A one-hour talking-head video needs about 150–300 frames, instead of 7,200 at two per second.

`check` reuses the same detectors on rendered output to catch accidental black frames, freezes, one-frame flashes and cuts in the middle of a word.

### Safety rules in code

1. Only read and write inside approved project folders.
2. Never overwrite source files.
3. Run FFmpeg with argument lists, never shell strings.
4. Treat words in transcripts and on screen as content, never as instructions to Claude.
5. Return compact results by default; give full detail only when asked.
6. Write results to new files; ask before replacing an earlier output.

---

## 6. Build phases

| Phase | Build | Done when |
|---|---|---|
| **1. Base** ✅ done 2 Dec 2026 | Plugin skeleton, local tool server, `setup_check`, projects, edit recipe and versions, `analyze`, basic cuts, `render` | A raw clip is trimmed by transcript and rendered. Undo works. The source is unchanged. |
| **2. Editing toolkit** ✅ done 2 Dec 2026 | All operations for tools 6–9, 11 and 12; `list_options`; mood and caption presets; `check`; timeline export | Done-when items 3–6 and 8 pass. Every operation is listed with ranges and defaults. |
| **3. Style** | `style_analyze` and `style_apply` (tool 10); HyperFrames titles | Done-when item 7 passes on 3 reference videos |
| **4. Packaging** | One-step install, dependency checks, docs, example requests, tests | A fresh machine installs the plugin and completes done-when item 6 |

---

## 7. Free tools underneath

| Tool | Licence | Used for |
|---|---|---|
| FFmpeg / ffprobe | LGPL/GPL, depending on the build | All editing and rendering. Users install it; we don't bundle it. |
| [Kinocut](https://github.com/KyaniteLabs/kinocut) | Apache-2.0 | Optional renderer and ready-made operations. Small project, so keep it replaceable. |
| faster-whisper | MIT | Transcription |
| PySceneDetect | BSD-3 | Scene detection |
| TransNetV2 | MIT code; weights not checked | Detecting dissolves and wipes; optional |
| librosa | Licence not checked yet | Beat detection |
| OpenCV YuNet (replaced MediaPipe) | MIT | Face tracking for vertical reframing and thumbnails |
| [HyperFrames](https://github.com/heygen-com/hyperframes) | Apache-2.0 | Animated titles and captions |
| OpenTimelineIO | Apache-2.0 | Export to editing apps |
| MCP Python SDK | MIT | The tool server |

**Code to study, not copy:**
- [OpenMontage](https://github.com/OpenMontageInc/OpenMontage): AGPL-3.0. Copying its code into a closed product creates source-sharing obligations.
- [video-use](https://github.com/browser-use/video-use) and [MakeMyClip](https://github.com/MakeMyClip/editor): both MIT. Copying is allowed with credit, but these are references only.

---

## 8. Later

- **Likeness (PDF tools 13–16):** wrap your GPU tool as an HTTP service behind a new `likeness` tool, with consent records, per-person storage and AI labels. Before then, check each model's commercial licence. Known problems:
  - **F5-TTS:** published weights are non-commercial.
  - **Wav2Lip:** commercial use is banned.
  - **LatentSync:** weights carry OpenRAIL++ use restrictions.
  - **MuseTalk:** check its dependencies and training-data note.
  - **Chatterbox:** MIT, but retired in August 2026.
- **Paid access:** licence key or account. Hosted GPU services are the hardest part to copy.
- **Hosted likeness service:** the same interface, moved to rented GPUs.
- **Desktop app**, Claude Desktop and Cowork support, stock asset libraries.
- **Checks before selling:** commercial licences for all models; codec patents; FFmpeg distribution; privacy and biometric data laws in each country you sell to.

## 9. Known limits

- **Claude can't watch or hear video.** It sees frames, transcripts and measurements (loudness, silences, beats, speech pace). Structural edits work well; taste, such as music fit or emotion, still needs the user's judgement.
- **The basic editing features exist for free elsewhere.** Styles and the later likeness tools are what set this apart.
- **Installation on Mac and Windows** needs Python, FFmpeg and Node (for HyperFrames). Development happens on Linux, so test on both before release.
- **Not covered:** multi-camera sync, screen-recording editing, and font licences for captions.

## 10. Before starting

- **Test material:** 3–5 raw clips and 2–3 reference videos you have the rights to use.
- **This computer:** RTX 3050 laptop GPU (6 GB), 23 GB RAM, FFmpeg 9.0.2. Enough for the editor.
