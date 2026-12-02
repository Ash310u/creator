# Video Toolkit for Claude Code

A Claude Code plugin that lets Claude edit video by calling tools with adjustable settings. There is no editor screen: you describe the edit, Claude uses the tools, and you adjust the result by asking.

Your footage is never changed. Every edit is a step in a versioned **recipe**, and rendering reads the original files, so any change can be tweaked or undone.

Status: **phase 1 (base)**. See [PROJECT_PLAN.md](PROJECT_PLAN.md) for the full plan.

## What it can do now

| Tool | What it does |
|---|---|
| `setup_check` | Reports missing requirements and how to fix them |
| `project_open` | Creates a project from footage files, or opens one |
| `analyze` | Silences, loudness, shots and a word-timed transcript (cached) |
| `transcript` | Reads the transcript, with word timings if asked |
| `search` | Finds spoken words, pauses or shots |
| `frames` | Labelled contact sheets: one frame per shot plus one every 30 s in long shots, or dense frames around a moment |
| `list_options` | Every operation's settings, ranges, defaults and presets |
| `edit` | Adds, updates, removes, enables or disables recipe steps; saves a new version |
| `get_recipe` | Shows the steps, and optionally which source ranges play |
| `history` | Lists versions or restores one |
| `render` | Renders a version with a preset (`preview`, `youtube_1080p`, `youtube_4k`, `master`) |
| `get_job` | Checks or cancels a background render or analysis |

Edit operations so far: `trim`, `cut` (snaps to word boundaries), `remove_silence` (presets `gentle`, `natural`, `tight`, `jumpcut`) and `sequence`.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- FFmpeg 6 or newer, with `ffmpeg` and `ffprobe` on your PATH
- Optional: an NVIDIA GPU for faster encoding. Transcription also uses it if CUDA 12 cuBLAS and cuDNN 9 are installed; otherwise it runs on the CPU.

The first transcription downloads the chosen Whisper model (`small` is about 500 MB).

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

> Cut the pauses and the retakes from `raw/vlog.mp4`, then render a preview.

> Make it less tight.

> Undo that, and render the YouTube version.

## Project folder

```text
vlog_edit/
  project.json        sources and the current version
  versions/           one file per recipe version
  cache/              analysis results
  renders/            rendered videos
  frames/             contact sheets
```

## Development

```bash
uv run pytest            # all tests, including speech tests (downloads the Whisper 'base' model)
uv run pytest -m "not slow"
```
