"""Tracker jobs in the web app: Add (make a tracker like another and refresh it) and Refresh, started from /prices,
run in the background while the page polls their progress.

- TrackerJob: one job's stage, its listing-page counts, its end, and the event that stops it.
- TrackerJobRegistry: the newest few jobs, in memory; at most one runs at a time.
- start_add_job / start_refresh_job: start a task that holds WebServices.turn (as an Ask run does: the job uses the
  shared Carousell client) and runs the job's body on its own event loop in a worker thread, with its own SQLite
  connection: the harvest and the listing pages are synchronous and take minutes, so the app's loop must not run them.

Pure: the bookkeeping. I/O: the job bodies, through Carousell, the tracker model, SQLite and the trackers folder. The
job's thread writes `stage`, `pages_done` and `pages_total`; the event loop reads them; plain attribute writes need no
lock. Pydantic AI is imported only when a job runs, so importing the web app stays cheap.
"""

import asyncio
import logging
import sqlite3
import threading
from collections.abc import Callable, Coroutine
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from carousearch import storage
from carousearch.carousell.errors import CarousellError
from carousearch.config import DATABASE_FILE_NAME
from carousearch.market.tracker import refresh_tracker
from carousearch.market.tracker_creation import TrackerCreationError, draft_tracker_spec, harvest_sample_titles
from carousearch.market.tracker_drafting import new_search_request
from carousearch.market.tracker_spec import TRACKERS_DIR_NAME, TrackerSpec, save_tracker_spec
from carousearch.web.view_models import ErrorMessage, error_message_for

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from carousearch.web.services import WebServices

logger = logging.getLogger(__name__)

MAX_KEPT_JOBS = 10
SHUTDOWN_GRACE_SECONDS = 5.0
JOB_FAILED_MESSAGE = ErrorMessage("Failed. The terminal running carousearch web has the details.")
STOPPED_MESSAGE = ErrorMessage("Stopped: carousearch web shut down.")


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


# --- the job bodies (I/O) -----------------------------------------------------------------------------------------


def start_add_job(services: "WebServices", template: TrackerSpec, name: str, title: str) -> TrackerJob:
    """Record a job that makes tracker `name` from `template` and start it; returns at once."""
    job = services.tracker_jobs.start(name, title, services.screening.clock())
    start_job_task(services, job, lambda: add_tracker_body(job, services, template), f"tracker-add-{name}")
    return job


def start_refresh_job(services: "WebServices", spec: TrackerSpec) -> TrackerJob:
    job = services.tracker_jobs.start(spec.name, spec.title, services.screening.clock())
    start_job_task(services, job, lambda: refresh_tracker_body(job, services, spec), f"tracker-refresh-{spec.name}")
    return job


def start_job_task(
    services: "WebServices", job: TrackerJob, body: Callable[[], Coroutine[Any, Any, None]], name: str
) -> None:
    services.tracker_jobs.keep_task(asyncio.create_task(run_job(job, services, body), name=name))


async def run_job(job: TrackerJob, services: "WebServices", body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Hold the turn and run the body on its own event loop in a worker thread; the job ends finished, or failed with
    a short message (the details go to the log). Never a silent death."""
    import pydantic_ai
    from pydantic_ai.exceptions import AgentRunError, UserError

    pydantic_ai.BANNER_ENABLED = False  # the terminal running carousearch web is its log
    clock = services.screening.clock
    try:
        async with services.turn:
            await asyncio.to_thread(asyncio.run, body())
        job.finish(clock())
    except TrackerCreationError as error:
        job.fail(ErrorMessage(str(error)), clock())
    except CarousellError as error:  # a block stops the job at once; nothing retries
        logger.warning("Tracker job %s: Carousell request failed: %s: %s", job.tracker_name, type(error).__name__,
                       error)
        job.fail(error_message_for(error), clock())
    except TrackerJobStopped:
        job.fail(STOPPED_MESSAGE, clock())
    except (AgentRunError, UserError) as error:
        logger.warning("Tracker job %s: the model failed: %s: %s", job.tracker_name, type(error).__name__, error)
        job.fail(JOB_FAILED_MESSAGE, clock())
    except asyncio.CancelledError:
        job.fail(STOPPED_MESSAGE, clock())
        raise
    except Exception:  # never a silent death: the job says it failed and the log has the traceback
        logger.exception("Tracker job %s failed", job.tracker_name)
        job.fail(JOB_FAILED_MESSAGE, clock())


async def add_tracker_body(job: TrackerJob, services: "WebServices", template: TrackerSpec) -> None:
    """Harvest the new search, draft the fields, save the spec, then refresh it; in the job's thread."""
    from carousearch.market.field_drafter import FieldDrafter

    data_dir = require_data_dir(services)
    model = tracker_model_for(services)
    search = new_search_request(template, job.title)
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        job.begin_stage(JobStage.SEARCHING)
        clock = services.screening.clock
        titles = harvest_sample_titles(services.carousell, connection, search, template.limits, clock)
        job.begin_stage(JobStage.DRAFTING)
        drafter = FieldDrafter(model)
        spec = await draft_tracker_spec(drafter, template, job.tracker_name, job.title, search, titles)
        save_tracker_spec(data_dir / TRACKERS_DIR_NAME, spec)
        await read_tracker(job, services, connection, spec, model)


async def refresh_tracker_body(job: TrackerJob, services: "WebServices", spec: TrackerSpec) -> None:
    """Refresh an existing tracker; in the job's thread."""
    data_dir = require_data_dir(services)
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        await read_tracker(job, services, connection, spec, tracker_model_for(services))


async def read_tracker(
    job: TrackerJob, services: "WebServices", connection: sqlite3.Connection, spec: TrackerSpec, model: "Model"
) -> None:
    """refresh_tracker with the tracker model; its facts are keyed by services.tracker_model, as the pages read them."""
    from carousearch.agent.cost import UsageLedger
    from carousearch.agent.worker import WorkerJudge

    job.begin_stage(JobStage.SEARCHING)
    worker = WorkerJudge(model, services.tracker_model, UsageLedger())
    refresh = await refresh_tracker(
        services.carousell, connection, spec, worker, services.screening.clock, progress=job.record_reading
    )
    logger.info("Tracker %s refreshed: %d pages fetched, %d facts saved", spec.name, refresh.details_fetched,
                refresh.facts_saved)


def tracker_model_for(services: "WebServices") -> "Model":
    from carousearch.language_models import build_model

    return services.tracker_language_model or build_model(services.tracker_model, services.tracker_keys)


def require_data_dir(services: "WebServices") -> Path:
    assert services.data_dir is not None, "the routes start a job only with a data folder"
    return services.data_dir
