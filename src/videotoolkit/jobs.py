"""Background jobs for slow work (rendering, transcription).

Tools start a job, wait a short while, and return either the result or a
job id that `get_job` can check later. Claude is never blocked for minutes.
"""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any


class Cancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    kind: str
    description: str
    status: str = "running"  # running | done | failed | cancelled
    progress: float = 0.0
    result: Any = None
    error: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    _done: threading.Event = field(default_factory=threading.Event, repr=False)

    def report(self, fraction: float) -> None:
        self.progress = max(self.progress, min(1.0, fraction))
        if self._cancel.is_set():
            raise Cancelled()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def status_text(self) -> str:
        elapsed = (self.finished or time.time()) - self.started
        text = f"Job {self.id} ({self.kind}: {self.description}) {self.status}"
        if self.status == "running":
            text += f", {self.progress:.0%} after {elapsed:.0f}s"
            if self.progress > 0.05:
                text += f", about {elapsed / self.progress - elapsed:.0f}s left"
        else:
            text += f" after {elapsed:.0f}s"
        if self.error:
            text += f"\nError: {self.error}"
        return text


class JobManager:
    def __init__(self, workers: int = 2):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vtk-job")
        self._jobs: dict[str, Job] = {}

    def start(self, kind: str, description: str, work: Callable[[Job], Any]) -> Job:
        job = Job(id=uuid.uuid4().hex[:8], kind=kind, description=description)
        self._jobs[job.id] = job

        def runner() -> None:
            try:
                job.result = work(job)
                job.status = "done"
                job.progress = 1.0
            except Cancelled:
                job.status = "cancelled"
            except Exception as exc:  # report every failure to Claude
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.result = traceback.format_exc(limit=3)
            finally:
                job.finished = time.time()
                job._done.set()

        self._pool.submit(runner)
        return job

    def get(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise KeyError(f"No job '{job_id}'. Jobs are kept only while the tool server runs.") from None

    def wait(self, job: Job, seconds: float) -> bool:
        return job._done.wait(timeout=max(0.0, seconds))

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        job._cancel.set()
        return job

    def recent(self, limit: int = 10) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.started, reverse=True)[:limit]
