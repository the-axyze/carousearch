"""Tracker jobs in the web app: Add (make a tracker like another and refresh it) and Refresh, started from /prices,
run in the background while the page polls their progress.

- TrackerJob: one job's stage, its listing-page counts, its end, and the event that stops it.
- TrackerJobRegistry: the newest few jobs, in memory; at most one runs at a time.

Pure: the bookkeeping. I/O: the job bodies. The job's thread writes `stage`, `pages_done` and `pages_total`; the event
loop reads them; plain attribute writes need no lock.
"""

import asyncio
import threading
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from carousearch.web.view_models import ErrorMessage

MAX_KEPT_JOBS = 10
SHUTDOWN_GRACE_SECONDS = 5.0


class JobStage(StrEnum):
    WAITING = "waiting"  # for the turn: a search or an Ask run is using Carousell
    SEARCHING = "searching"
    DRAFTING = "drafting"
    READING = "reading"


class TrackerJobStopped(Exception):
    """Raised in the job's thread when the job is stopped (the app is shutting down)."""


@dataclass
class TrackerJob:
    tracker_name: str
    title: str  # the page heading while the spec does not exist yet
    started_at: datetime
    stage: JobStage = JobStage.WAITING
    pages_done: int = 0
    pages_total: int = 0
    finished_at: datetime | None = None
    error: ErrorMessage | None = None
    stop_requested: threading.Event = field(default_factory=threading.Event)

    @property
    def running(self) -> bool:
        return self.finished_at is None

    def begin_stage(self, stage: JobStage) -> None:
        self.raise_if_stopped()
        self.stage = stage

    def record_reading(self, done: int, total: int) -> None:
        """refresh_tracker's progress callback (market.tracker.ReadProgress)."""
        self.raise_if_stopped()
        self.stage, self.pages_done, self.pages_total = JobStage.READING, done, total

    def raise_if_stopped(self) -> None:
        if self.stop_requested.is_set():
            raise TrackerJobStopped

    def finish(self, now: datetime) -> None:
        self.finished_at = now

    def fail(self, error: ErrorMessage, now: datetime) -> None:
        self.error, self.finished_at = error, now


class TrackerJobRegistry:
    def __init__(self, limit: int = MAX_KEPT_JOBS) -> None:
        self._limit = limit
        self._jobs: list[TrackerJob] = []  # oldest first
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, tracker_name: str, title: str, now: datetime) -> TrackerJob:
        """Record a new job, waiting; RuntimeError when one is running. The oldest beyond the limit are forgotten."""
        if self.active() is not None:
            raise RuntimeError("a tracker job is already running")
        job = TrackerJob(tracker_name=tracker_name, title=title, started_at=now)
        self._jobs = [*self._jobs, job][-self._limit :]
        return job

    def latest_for(self, tracker_name: str) -> TrackerJob | None:
        """The newest job for this tracker, running or not."""
        return next((job for job in reversed(self._jobs) if job.tracker_name == tracker_name), None)

    def active(self) -> TrackerJob | None:
        return next((job for job in reversed(self._jobs) if job.running), None)

    def keep_task(self, task: "asyncio.Task[None]") -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def stop(self, grace_seconds: float = SHUTDOWN_GRACE_SECONDS) -> None:
        """Ask every job to stop at its next check, and give the task in flight a moment (the app is shutting down)."""
        for job in self._jobs:
            job.stop_requested.set()
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=grace_seconds)
