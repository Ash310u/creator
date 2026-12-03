# Video Toolkit for Claude Code

A Claude Code plugin that lets Claude edit video by calling tools with adjustable settings. There is no editor screen: you describe the edit, Claude uses the tools, and you adjust the result by asking.

Your footage is never changed. Every edit is a step in a versioned **recipe**, and rendering reads the original files, so any change can be tweaked or undone.

Status: **phases 1 and 2 done** (base and editing toolkit). See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the full plan.

## What it can do now

| Tool | What it does |
|---|---|
| `setup_check` | Reports missing requirements and how to fix them |
| `project_open` | Creates a project from footage files, or opens one |
| `analyze` | Silences, loudness, shots and a word-timed transcript (cached) |
| `transcript` | Reads the transcript, with word timings if asked |
| `search` | Finds spoken words, pauses or shots |
| `frames` | Labelled contact sheets: one frame per shot plus one every 30 s in long shots, or dense frames around a moment; works on renders too |
| `list_options` | Every operation's settings, ranges, defaults and presets |
| `edit` | Adds, updates (including switching presets), removes, enables or disables recipe steps; saves a new version |
| `get_recipe` | Shows the steps, and optionally which source ranges play |
| `history` | Lists versions or restores one |
| `render` | Renders a version with a preset |
| `check` | Finds clipped words, glitchy short shots, captions outside the safe area, black or frozen video, and loudness or peak problems |
| `thumbnail` | Suggests the best frames, or exports one cropped around the face with optional text |
| `export_timeline` | FCPXML (Final Cut, Resolve), Premiere XML or OTIO, plus an SRT of the captions |
| `get_job` | Checks or cancels a background render or analysis |

**One-call tools** (each does a whole job, so Claude needs far fewer steps):

| Tool | What it does |
|---|---|
| `build_from_script` | A whole edit from a narration script: `[image:]`, `[video:]`, `[chapter:]`, `[title:]` and `[end]` markers are placed on their words, with cross-dissolves; captions use the script's spelling |
| `style` | Applies a whole look (pacing, grade, captions, music, fades, loudness): `documentary`, `shorts_bold`, `podcast_clip`, `ugc_ad`, `clean`, or a saved one |
| `review` | Renders a preview, checks it, returns one contact sheet of problem moments and visual changes, and renders the final presets if nothing is wrong |
| `create_asset` | Narration (Kokoro voices), an original music bed, or an end card |
| `find_images` | Searches NASA, Wikimedia Commons and Openverse for public-domain, CC0 and CC BY images; downloads picks and records credits |
| `project_status` | A short summary of a project, so a fresh session can continue |

Photos used as B-roll get a slow, face-aimed pan-and-zoom. The plugin also ships a `video-researcher` agent (Haiku) that returns a short research brief.

### Edit operations

| Group | Operations (presets) |
|---|---|
| Cut | `trim`, `cut` (snaps to word edges), `remove_silence` (gentle, natural, tight, jumpcut) |
| Time | `speed` (slow_motion, fast, timelapse), `transition` (dissolve, dip_to_black, quick_wipe and 19 styles), `fade` |
| Frame | `zoom` (subtle, punch_in, close_up), `crop`, `reframe` (face, center, blur, pad) |
| Look | `color` (neutral, warm, cool, moody, vintage, vibrant, cinematic, bw; plus LUTs) |
| Text | `captions` (clean, bold_yellow, boxed, karaoke, minimal), `text` (title, lower_third, label, end_card) |
| Overlay | `image` (logo, watermark), `broll` |
| Audio | `volume`, `clean_audio` (light, medium, strong), `music` with ducking (background, upbeat, intro_only), `loudness` (youtube, podcast, broadcast, off) |

### Render presets

`preview`, `preview_vertical`, `youtube_1080p`, `youtube_4k`, `shorts` (1080x1920 for Shorts, Reels and TikTok), `square`, `portrait_4x5` and `master`. One recipe renders to any of them. Other shapes are reframed to follow the speaker's face, and captions resize for vertical video. Loudness is normalised to -14 LUFS with peaks kept under -1 dBTP, except for `master`. Presets never enlarge footage.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- FFmpeg 6 or newer, with `ffmpeg` and `ffprobe` on your PATH
- Optional: an NVIDIA GPU for faster encoding. Transcription also uses it if CUDA 12 cuBLAS and cuDNN 9 are installed; otherwise it runs on the CPU.

First use downloads:
- the chosen Whisper model (`small` is about 500 MB)
- the YuNet face detector (230 KB, MIT licence) to `~/.cache/videotoolkit`. If that download fails, OpenCV's bundled detector is used instead.

## Install (local development)

```bash
cd /path/to/creator
uv sync                      # install the Python dependencies once
claude plugin marketplace add ./
claude plugin install video-toolkit@video-toolkit-dev
```

Or try it for one session without installing:

```bash
claude --plugin-dir /path/to/creator
```

Start Claude Code in the folder that contains your footage. Tools can only read and write inside that folder. To allow more folders, set `VTK_ROOTS`, with paths separated by `:` (or `;` on Windows).

## Example

> Cut the pauses and retakes from `raw/vlog.mp4`, add captions, give it a warm look, and export a YouTube version and a vertical Short.

> Make it a bit less warm and make the captions bold yellow. Render just the Short again.

> Undo that, add `music/bed.mp3` quietly under the speech, and export the timeline for Premiere.

## Project folder

```text
vlog_edit/
  project.json        sources and the current version
  versions/           one file per recipe version
  cache/              analysis results
  renders/            rendered videos
  frames/             contact sheets
  thumbnails/         exported thumbnails
  exports/            timelines and caption files for other editors
```

## Development

```bash
uv run pytest            # all tests, including speech tests (downloads the Whisper 'base' model)
uv run pytest -m "not slow"
```
