"""A short summary of where a project stands, so a fresh session can pick up the work cheaply."""

from __future__ import annotations

import os
import re
from collections import Counter

from . import analysis, timeline
from .project import Project


def summary(project: Project) -> str:
    ver = project.load_version()
    lines = [f"Project '{project.data.name}' at {project.root}",
             f"Current version {ver.version} of {len(project.versions())}: {ver.note[:120]}"]
    has_transcript = {}
    for sid, src in project.data.sources.items():
        t = analysis.latest_transcript(project, sid)
        has_transcript[sid] = bool(t)
        extra = f", transcript ({sum(len(s['words']) for s in t['segments'])} words)" if t else ", no transcript"
        lines.append(f"  {sid}: {os.path.basename(src.path)} - {src.info.duration:.1f}s{extra}")
    if changed := project.changed_sources():
        lines.append(f"  WARNING: source(s) {', '.join(changed)} changed or are missing.")

    steps = [s for s in ver.steps if s.enabled]
    if steps:
        ops = Counter(s.op for s in steps)
        groups = Counter(s.group for s in steps if s.group)
        lines.append("Edit: " + ", ".join(f"{n}x {op}" if n > 1 else op for op, n in ops.items())
                     + (f" (from {', '.join(groups)})" if groups else ""))
        tl = timeline.compile_version(project, ver)
        lines.append(f"Result: {tl.summary()}" + (f", {len(tl.warnings)} warning(s)" if tl.warnings else ""))
    else:
        lines.append("Edit: no steps yet (plays all sources in full).")

    renders = sorted(project.renders_dir().glob("*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
    latest_rendered = 0
    if renders:
        lines.append("Latest renders: " + ", ".join(f.name for f in renders[:5]))
        nums = [int(m.group(1)) for f in renders if (m := re.match(r"v(\d+)-", f.name))]
        latest_rendered = max(nums, default=0)

    todo = []
    if not all(has_transcript.values()):
        todo.append("analyze the sources without a transcript")
    if not steps:
        todo.append("build the edit (build_from_script, style, or edit)")
    elif latest_rendered < ver.version:
        todo.append(f"review version {ver.version} (not rendered yet)")
    if todo:
        lines.append("Next: " + "; ".join(todo) + ".")
    return "\n".join(lines)
