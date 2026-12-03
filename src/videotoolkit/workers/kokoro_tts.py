"""Text to speech with Kokoro, run as a separate program.

Kokoro's ONNX runtime package depends on GPL-licensed phonemizer and espeak-ng,
so the toolkit never imports it: it starts this script in its own environment
(`uv run --no-project --with kokoro-onnx ...`) and exchanges files with it.

Usage: python kokoro_tts.py job.json
job.json: {"model", "voices", "voice", "speed", "lang", "paragraphs": [[sentence, ...], ...],
           "sentence_pause", "paragraph_pause", "lead_in", "out"}
"""

import json
import sys
import wave

import numpy as np
from kokoro_onnx import Kokoro

job = json.load(open(sys.argv[1], encoding="utf-8"))
kokoro = Kokoro(job["model"], job["voices"])
pieces, rate = [], 24000
total = sum(len(p) for p in job["paragraphs"]) or 1
done = 0
for paragraph in job["paragraphs"]:
    for sentence in paragraph:
        audio, rate = kokoro.create(sentence, voice=job["voice"], speed=job["speed"], lang=job["lang"])
        pieces += [audio, np.zeros(int(rate * job["sentence_pause"]), np.float32)]
        done += 1
        print(f"progress {done / total:.3f}", flush=True)
    pieces.append(np.zeros(int(rate * max(0.0, job["paragraph_pause"] - job["sentence_pause"])), np.float32))
audio = np.concatenate([np.zeros(int(rate * job["lead_in"]), np.float32), *pieces])
pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
with wave.open(job["out"], "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    w.writeframes(pcm.tobytes())
print(f"done {len(audio) / rate:.2f}", flush=True)
