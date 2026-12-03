# Claude Video Toolkit: plan

Version 4, 3 Dec 2026. Replaces version 3.

**What changed:** version 3 planned an editor that Claude drives step by step. That editor is built (phases 1 and 2, 15 tools, 70 tests). Making the Hawking videos with it showed the cost of that approach: about $7.70 and 57 Claude steps, and about 64% of that was spent re-reading the conversation. Version 4 keeps the editor as the base and adds a cheap path on top of it. It also widens the goal to a general short-form editor for agency editors.

---

## 1. Goal

> **A Claude Code plugin that edits any kind of footage into short-form content. The editor gives footage plus a style: a reference video, a description in words, or a client's brand kit. The plugin produces the closest matching edit, and it does so in a few cheap steps rather than dozens.**

**Who it's for:** an editor at a marketing agency who makes Shorts, Reels and TikToks for many clients, from whatever footage each client supplies.

### Done when

1. **Reference match.** Given a reference video and the user's footage, the plugin produces an edit of the user's footage and a **similarity score** per style element (pacing, captions, colour, audio, structure). The score is at least 80% on 3 test pairs of the same video type. Elements it can't match are listed.
2. **Style from words.** "Fast cuts, bold yellow captions, hook in 2 s, upbeat" produces a style profile the editor can read and correct, and an edit that follows it.
3. **Brand kit.** A client's logo, fonts, colours, intro, outro, music and banned words are applied, and they always win over other style sources.
4. **Any footage type in scope.** Talking head, podcast or interview; tutorial or screen recording; vlog or travel; event montage; stills plus narration. Each produces a usable video map and edit.
5. **Unknown requests still work.** When no template fits, Claude builds the edit from the video map with the general tools.
6. **Batches.** One recording produces 5–10 Shorts, or hook variations, in **one** Claude call, delivered for each platform.
7. **Token budget** (measured, not estimated):
   - **Template path:** at most 5 Claude steps per video.
   - **Video from nothing:** at most 15 Claude steps.
   - **Tool replies:** under about 1,500 tokens by default.
   - **Long footage:** a 2-hour video costs Claude about the same as a 5-minute one.
8. **Everything from version 3 still holds:**
   - Originals are never changed.
   - Every result is a version that can be tweaked and undone.
   - Each video is rendered in one pass from the originals.

### Not part of this goal

- Voice cloning, avatars, lip sync (PDF tools 13–16): later, through the reserved `likeness` slot.
- A hosted online service (uploads, GPU servers, accounts, billing): later. The core is designed so that it can move to a server.
- Long-form features such as feature films and multi-camera sync.

---

## 2. Design rules

These follow from the cost analysis of the Hawking run.

1. **The cheapest step is one Claude never has to take.** Tools do a whole job in one call and send back a short reply. Claude does not write code, read web pages or make many small edits for common jobs.
2. **Code runs the steps; models are helpers.**
   - Code and local models do analysis, rendering and checks.
   - **gpt-oss-120b on Groq** handles judgement work in separate, bounded calls that never build up a conversation.
   - **Claude** talks to the user, handles unusual requests and does the final visual review.
3. **Understand once, then work from the map.** Each piece of footage is analysed once into a compact **video map** saved on disk. Nothing sends raw video or a full transcript to Claude.
4. **Pipelines are shortcuts, not walls.** A template produces a normal editable version. If no template fits, Claude falls back to the general tools.
5. **Measure, don't guess.** Style matching is checked by measuring the output the same way as the reference. Token use is measured on fixed test requests at each phase.
6. **Replies are short by default.** Detail comes only when asked for (by page or by ID).

---

## 3. Architecture

```text
Editor ──talks to──► Claude Code
                        │  skills: edit-video, short-form, agency workflow
                        │  agent:  researcher (cheaper Claude model)
                        ▼
┌────────────────────── TOOL SERVER (local MCP, Python) ──────────────────────┐
│                                                                             │
│  CLIENT WORKSPACE   brand kit · saved styles · assets · releases · history  │
│        │                                                                    │
│  VIDEO MAP ◄─ analysis: speech · shots · shot descriptions · sounds ·       │
│        │      on-screen text · people · embeddings · video type             │
│        ▼                                                                    │
│  STYLE PROFILE ◄─ reference video (measured) │ words (gpt-oss) │ brand kit   │
│        │                                                                    │
│  PLANNER (gpt-oss) ── request + map outline + profile ──► template + settings│
│        │                                        └─ "no match" ─► Claude      │
│        ▼                                                                    │
│  TEMPLATES (YAML)  short_from_long · talking_head_ad · tutorial · vlog ·     │
│        │           event_montage · documentary_from_script · …              │
│        ▼                                                                    │
│  EDIT RECIPE + VERSIONS  (built: 19 operations, timeline, versions)         │
│        ▼                                                                    │
│  RENDER ─► CHECK ─► COMPARE WITH STYLE ─► adjust (code loop) ─► REVIEW       │
│        ▼                                                                    │
│  DELIVERY  per-platform files · covers · SRT · post text · timeline export  │
│                                                                             │
│  ASSETS  still_motion · narrate · music_bed · end_card · find_images         │
└─────────────────────────────────────────────────────────────────────────────┘
      │ local, free                         │ text only, over HTTPS
FFmpeg, faster-whisper, PySceneDetect,   Groq: gpt-oss-120b
OpenCV, vision captioner, OCR,           (planner, labels, scripts,
audio tagger, embeddings, Kokoro         style-from-words)
```

### Who does what

| Work | Done by | Claude tokens |
|---|---|---|
| Analysis, rendering, checks, style measurement, the adjust loop | Code and local models | None |
| Section labels, map links, style from words, choosing moments, scripts, post text, choosing a template | gpt-oss-120b (Groq) | None; small separate calls |
| Web research | Researcher agent shipped with the plugin, on a cheaper Claude model | Only its short brief |
| Talking to the editor, unusual requests, final review of a contact sheet, tweaks | Claude | A few steps |

The gpt-oss calls go through one **helper interface** in the server. It handles:
- a provider switch, so Groq can be swapped for another provider;
- a token count and a size limit on every prompt;
- splitting large inputs into smaller prompts;
- checking every reply against a schema, and retrying if it fails;
- rate limiting;
- caching replies by a hash of the input.

**If no Groq key is set:** fall back to code-only rules where possible, otherwise to Claude. That costs more, and the reply says so.

---

## 4. The video map

The map is built once per source file and cached by the file's fingerprint. All later steps read it.

### Layers

| Layer | Made by | Status |
|---|---|---|
| Words with timings | faster-whisper | Built |
| Shots, silences, loudness | PySceneDetect, FFmpeg | Built |
| Faces | OpenCV YuNet | Built |
| **Shot descriptions**: one short line per shot, from one frame | Local vision captioner (e.g. Florence-2) | New |
| **On-screen text** | Local OCR (e.g. RapidOCR or PaddleOCR) | New |
| **Sounds**: music, speech, laughter, applause, silence | Local audio tagger (e.g. YAMNet) | New |
| **Beats and energy** | librosa | New |
| **Same person across shots** | Face embeddings. **Off by default; needs consent.** | New |
| **Search by meaning** | Text and image embeddings (e.g. all-MiniLM-L6-v2, SigLIP) | New |
| **Sections and their labels; video type** | gpt-oss over the compact layers | New |

### Structure
- **Units:** moment → scene → section.
- **Links:** next, same topic, same person, same place, callback to an earlier moment, answers a question. These links are used, unlike Trimora's placeholder graph.
- **Video type:** talk/podcast, interview, tutorial/screen, vlog, event, montage, stills plus narration, unknown.

### What Claude gets
- `video_map`: an outline of about 1–2k tokens. It lists the type, the sections with labels and times, the people, the music, and key moments.
- `find("…")`: meaning-based search across speech, shot descriptions and on-screen text.
- `moment(id)`: details of one moment, optionally with a contact sheet.

**Speed:** shot descriptions cost GPU time, one frame per shot. Customers without an NVIDIA GPU get a **basic map** without shot descriptions; their CPU-only map takes longer.

---

## 5. Style profiles

**One profile format, three ways to fill it.** A profile is a JSON file of about 1k tokens.

| Element | Measured from a reference by | Applied by |
|---|---|---|
| Structure: hook length, section order, call to action, total length | Map sections | gpt-oss fills each section with the user's moments |
| Pacing: shot-length curve, cut rate, gaps between words | Shots, words | Cuts and pause removal tuned to match |
| Cut style: on word ends, mid-sentence, on beats | Comparing cut times with words and beats | Cut rules |
| Zooms and framing: punch-in rate and size, shape | Face size changes between shots | `zoom` and `reframe` |
| B-roll share | Shot descriptions | B-roll placement |
| Captions: position, size, words per line, colours, highlight, case | OCR and colour sampling | Caption settings; nearest available font |
| Colour look | Brightness, contrast, saturation and colour-temperature statistics | `color`, or a LUT built from the reference |
| Transitions | How frames change across each cut | `transition` |
| Audio: music level, ducking depth, loudness, sound effects on cuts | Audio tagger, loudness | `music`, `loudness` |

**Sources and priority:**
1. **Brand kit** (must follow)
2. **The editor's words:** gpt-oss turns the description into profile values and shows them for correction.
3. **Reference video:** measured by code.
4. **Template defaults**

**The compare loop:**
1. Render a low-resolution preview.
2. Measure it the same way as the reference.
3. Adjust the settings in code and repeat, at most 3 times.
4. Report a score for each element, plus what couldn't be matched (missing footage types, custom animations, exact fonts).

**Rules:**
- Profiles keep **measurements only**. Music, graphics or footage from a reference are never copied.
- **Style packs** (add-on 2) are saved profiles: built-in ones such as `documentary`, `podcast_clip` and `ugc_ad`, plus each client's own.

---

## 6. Templates, planner and fallback

- **A template is a YAML file:**
  - which video types it suits;
  - which map queries choose moments;
  - target lengths;
  - which operations to apply;
  - the default style;
  - which checks to run.
- **New templates are files, not code.**
- **The first templates:**
  - `short_from_long` (add-on 6, `make_short`)
  - `talking_head_ad`
  - `podcast_clip`
  - `tutorial_tidy`
  - `vlog_edit`
  - `event_montage`
  - `documentary_from_script`
- **Planner:** one gpt-oss call. It reads the request, the map outline and the style profile, then returns a template plus filled settings, or "no match". The reply is checked against a schema.
- **Fallback:** if there's no match, Claude builds the edit with the general tools, working from the map. This costs more, but it works for any request.
- **Pattern log** (only with the agency's consent):
  - Each fallback request and its final recipe are saved.
  - When similar requests repeat, Claude drafts a new template from those recipes.
  - **A person reviews it before release.**

---

## 7. Agency layer

| Need | Design |
|---|---|
| Many clients | `client` workspace with brand kit, saved styles, approved assets and music, talent releases, past videos |
| Platforms | Presets for TikTok, Reels, YouTube Shorts and LinkedIn: size, length limits, and the screen areas each app covers with buttons |
| Batches and variations | `make_video` with `count` or `variants` (e.g. 3 hooks). Code and gpt-oss make the variations, and Claude reviews one combined contact sheet. |
| Client feedback | `apply_feedback("0:12 caption wrong; shorter hook")`: gpt-oss turns the notes into edits, saved as a new version |
| Brand checks | Logo present, colours within the palette, caption spelling, required disclaimers, length limits, music licence recorded |
| Delivery pack | Files for each platform, cover images, SRT, and post text plus hashtags (gpt-oss) |

---

## 8. Tools Claude sees

The add-ons from the cost analysis map to tools as shown below. Most new work is **inside** a few tools, so the tool list stays short. Today the tool list costs about 4k tokens; the aim is under 7k.

| Tool | New or built | Add-on | Does |
|---|---|---|---|
| `make_video` | New | 6 + templates | Request → planner → template → version. Accepts `count`, `variants` and `platforms`. Returns "no match" with the reason. |
| `review` | New | 5 | Render preview → wait on the computer → check → compare with the style → one contact sheet of problem moments only |
| `build_from_script` | New | 1 | Script with `[image: …]`, `[chapter: …]` and `[broll: …]` markers placed on the words in one call |
| `style` | New | 2 | `create` (from a reference, words or a brand kit), `apply`, `compare`, `list` |
| `video_map` | New | 8 | Outline, `find`, `moment` |
| `create_asset` | New | 3 | `narrate` (Kokoro; later your GPU voice), `music_bed`, `end_card` |
| `find_images` | New | 4 | NASA, Wikimedia Commons and Openverse, licence-filtered; one contact sheet; credits saved |
| `client` | New | — | Workspace and brand kit |
| `apply_feedback` | New | — | Time-stamped notes → edits |
| `project_status` | New | 8 | Rebuilds the working state from disk for a fresh session |
| `edit` (+ `still_motion` operation) | Built, extended | 3, 8 | Pan-and-zoom on stills becomes an operation; replies become a one-line change summary |
| `setup_check`, `project_open`, `analyze`, `transcript`, `search`, `frames`, `list_options`, `get_recipe`, `history`, `render`, `check`, `thumbnail`, `export_timeline`, `get_job` | Built | — | Kept for the fallback path. `transcript` and `get_recipe` reply in pages. |

**Researcher agent (add-on 7)** is shipped in the plugin's `agents/` folder and runs on a cheaper Claude model. It returns a brief of facts with sources and image ideas, and the web pages never enter the main conversation.

**Typical Claude flow on the template path:**
`video_map` → `make_video` → `review` → one or two `edit` or `apply_feedback` calls → done.

---

## 9. Build phases

Phases 1 and 2 are done. Each later phase ends with a **measured token test** against the Hawking baseline (≈ $7.70, 57 Claude steps).

| Phase | Build | Done when |
|---|---|---|
| **1. Base** ✅ 2 Dec 2026 | Plugin, server, projects, recipe and versions, analysis, cuts, render | — |
| **2. Editing toolkit** ✅ 2 Dec 2026 | 19 operations, `check`, `thumbnail`, timeline export | — |
| **3. Cheap path** ✅ built 3 Dec 2026 | `review` (5); short replies, paging and `project_status` (8); `build_from_script` (1); `still_motion` operation (3); style packs (2) brought forward | The Hawking documentary, remade in a **fresh session** from the same assets, takes ≤ 20 Claude steps with no improvised scripts |
| **4. Assets and content** ✅ built 3 Dec 2026 | `create_asset`: `narrate`, `music_bed`, `end_card` (3); `find_images` (4); researcher agent (7) | "Make a 60-second video about X" with no material and no improvised scripts takes ≤ 15 steps |
| **5. Video map** | Shot descriptions, OCR, sound tags, beats, embeddings, sections, video type; gpt-oss helper interface; `video_map` tool | Maps for 5 footage types are correct when checked by hand; a 2-hour outline is under 2k tokens |
| **6. Style** | Style profiles from a reference, words or a brand kit; the compare loop and score; style packs (2) | Done-when items 1–3 pass |
| **7. Templates and planner** | Template engine, the first 7 templates, `make_video`, `make_short` (6), fallback to Claude | Done-when items 4, 5 and 7 pass |
| **8. Agency layer** | Client workspaces, platform presets, batches and variations, `apply_feedback`, brand checks, delivery pack | Done-when item 6 passes |
| **9. Patterns and packaging** | Pattern log and template proposals; install and setup checks on Mac and Windows; docs | A fresh machine completes the done-when tests |

### Measured result of phases 3 and 4 (3 Dec 2026)

The Hawking documentary (3:11, 1080p) and Short (1:01, vertical) were made again from nothing in a **fresh `claude -p` session** using only the plugin.

| | Before (this build conversation) | Fresh session with phases 3–4 |
|---|---|---|
| Cost | ≈ $7.70 | **$2.53** ($2.46 Opus + $0.07 Haiku researcher) |
| Claude steps | 57 | 71 |
| Context at the start | ~406k tokens | 33k tokens |
| Scripts written by Claude | narration, music, pan-and-zoom, image download | none |
| Checks | passed | passed (−14.1 / −14.2 LUFS) |

- **The cost target was met; the step targets (≤ 20 and ≤ 15) were not.**
- **Where the steps went:**
  - `find_images`: 23 calls plus about 5 debugging steps, because a rate-limited download crashed with a hidden error.
  - `thumbnail`: 7 calls, 2 of them errors.
  - Tool loading (`ToolSearch`): 4 calls.
- **Fixed in commit `2027558`:**
  - several searches in one call;
  - retries, with per-image failure messages;
  - JPEG renditions instead of huge originals;
  - thumbnails from still images.
- **Expected next run: about 40–45 steps** (an estimate, not yet measured).

Phases 3 and 4 come first because they have the biggest measured savings and reuse code we already have. The video map (phase 5) is what phases 6–8 depend on.

---

## 10. Free tools underneath

| Tool | Licence | Used for |
|---|---|---|
| FFmpeg / ffprobe | LGPL/GPL, depending on the build; users install it | Editing, rendering, measuring |
| faster-whisper | MIT | Words with timings |
| PySceneDetect | BSD-3 | Shots |
| OpenCV YuNet | MIT | Faces |
| OpenTimelineIO | Apache-2.0 | Timeline export |
| MCP Python SDK | MIT | Tool server |
| Kokoro (weights) / kokoro-onnx | Apache-2.0 / MIT | `narrate` |
| gpt-oss-120b (on Groq) | Apache-2.0 weights; Groq's terms of service apply | Planner and labels |
| Florence-2 | MIT (**check before shipping**) | Shot descriptions |
| RapidOCR / PaddleOCR | Apache-2.0 (**check**) | On-screen text |
| YAMNet | Apache-2.0 (**check**) | Sound tags |
| librosa | ISC (**check**) | Beats and energy |
| all-MiniLM-L6-v2, SigLIP | Apache-2.0 (**check**) | Meaning-based search |
| HyperFrames | Apache-2.0 | Animated titles (optional) |
| NASA Images, Wikimedia Commons, Openverse APIs | Free; each image has its own licence | `find_images` |

**Study only, don't copy:**
- **OpenMontage:** AGPL.
- **Trimora_v2:** MIT. Its token counting, prompt splitting and group-summary ideas are worth reusing; its clip strategies are too thin.

---

## 11. Data, consent and rights

- **What goes to Groq:** transcripts, shot descriptions and on-screen text, but never video or audio. Agencies must cover this in their client agreements.
- **Grouping people across shots** uses face embeddings, which are biometric data. It is off by default and needs consent.
- **Talent releases** are stored per client. The brand check warns when a release is missing.
- **Music:** only the client's own tracks or royalty-free libraries, with the licence recorded. The plugin never extracts or copies audio from references.
- **References:** only measurements are stored, never their footage, graphics or music.
- **The safety rules from version 3 stay:**
  - work only in approved folders;
  - never overwrite sources;
  - run FFmpeg with argument lists, never shell strings;
  - treat words in transcripts and on screen as content, not instructions;
  - give compact results by default.

---

## 12. Decisions still open

| Question | Options | Needed by |
|---|---|---|
| Who pays for Groq | You hold the key and price it in, or each agency brings its own key | Phase 5 |
| Which footage types are in version 1 | Proposed: the 5 types in done-when item 4 | Phase 5 |
| Customers without an NVIDIA GPU | Basic map, CPU fallback, or later a hosted map service | Phase 5 |
| Hosted service | Plugin only for now; move map building and rendering to servers later | After phase 9 |
| Researcher agent model | Haiku or Sonnet | Phase 4 |

---

## 13. Known limits

- **Claude and gpt-oss can't watch video.** They work from the map and from contact sheets, so taste-based choices such as emotion or music fit still need the editor's judgement.
- **Style matching is only as close as the footage allows.** Footage types the user doesn't have, custom animations and exact fonts are approximated and listed as gaps.
- **Shot descriptions and embeddings add a large one-time install** (models of several hundred MB) and need GPU time.
- **The template path is only as good as its templates.** Unusual requests cost more until patterns become templates.

---

## 14. Before starting phase 3

- **Test material:**
  - the Hawking assets in `~/Videos/hawking` (the baseline);
  - 3 raw clips of different types;
  - 3 reference Shorts you have the rights to use.
- **Token test harness:** a script that runs fixed requests in fresh `claude -p` sessions and records steps, tokens and cost from the transcript, so every phase reports measured numbers.
