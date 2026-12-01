"""The price trackers' read-only pages: GET /prices (one row per tracker spec in <data dir>/trackers) and
GET /prices/{name} (a tracker's price ranges). Thin: load in a worker thread, build the view, render. Stored data
only: no Carousell request, no model call. The loaders here do the SQLite and file I/O.

These routes open their own short-lived database connection instead of the shared one: they are read-only and must
not wait for the one-call-at-a-time lock (`WebServices.turn`) that an Ask run holds for its whole run.
"""

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi import Path as PathParameter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from carousearch import storage
from carousearch.config import DATABASE_FILE_NAME
from carousearch.market.facts import fields_key
from carousearch.market.price_ranges import PriceRangeReport, price_range_report
from carousearch.market.tracker import latest_tracker_runs, load_tracked_listings
from carousearch.market.tracker_spec import TRACKERS_DIR_NAME, TrackerSpec, list_tracker_specs
from carousearch.web.price_view_models import UNKNOWN_TRACKER_MESSAGE, tracker_page_view, tracker_row
from carousearch.web.routes import TEMPLATES, Services
from carousearch.web.view_models import GENERIC_ERROR_MESSAGE, ErrorMessage

logger = logging.getLogger(__name__)

router = APIRouter()

TrackerName = Annotated[str, PathParameter(pattern=r"^[a-z0-9-]{1,40}$")]


@dataclass(frozen=True)
class LoadedTracker:
    report: PriceRangeReport
    updated_at: datetime | None  # when its latest harvest finished; None before the first refresh


@router.get("/prices", response_class=HTMLResponse)
async def prices_page(request: Request, services: Services) -> HTMLResponse:
    """One row per tracker: title, listings kept, last updated."""
    trackers: list[LoadedTracker] | ErrorMessage = []
    if services.data_dir is not None:
        trackers = await load_in_thread(
            request, load_tracker_summaries, services.data_dir, services.tracker_model, services.screening.clock()
        )
    if isinstance(trackers, ErrorMessage):
        return TEMPLATES.TemplateResponse(request, "prices.html", {"error": trackers}, status_code=500)
    rows = [tracker_row(tracker.report, tracker.updated_at) for tracker in trackers]
    return TEMPLATES.TemplateResponse(request, "prices.html", {"rows": rows, "public_demo": services.public_demo})


@router.get("/prices/{name}", response_class=HTMLResponse)
async def tracker_page(
    request: Request,
    services: Services,
    name: TrackerName,
    section: Annotated[str | None, Query(max_length=60)] = None,
) -> HTMLResponse:
    """One section of a tracker's price ranges: its chips, a range bar per bar group, and its posts."""
    tracker: LoadedTracker | ErrorMessage | None = None
    if services.data_dir is not None:
        tracker = await load_in_thread(
            request, load_tracker_report, services.data_dir, name, services.tracker_model,
            services.screening.clock(),
        )
    if isinstance(tracker, ErrorMessage):
        return TEMPLATES.TemplateResponse(request, "price_tracker.html", {"error": tracker}, status_code=500)
    if tracker is None:
        context = {"error": UNKNOWN_TRACKER_MESSAGE}
        return TEMPLATES.TemplateResponse(request, "price_tracker.html", context, status_code=404)
    context = {
        "view": tracker_page_view(tracker.report, tracker.updated_at, section),
        "public_demo": services.public_demo,
    }
    return TEMPLATES.TemplateResponse(request, "price_tracker.html", context)


async def load_in_thread[Result](request: Request, work: Callable[..., Result], *arguments: Any) -> Result | ErrorMessage:
    """Run a blocking loader in a worker thread. A failure becomes a calm message; the log has the traceback."""
    try:
        return await run_in_threadpool(work, *arguments)
    except Exception:  # never a traceback in the page
        logger.exception("%s failed", request.url.path)
        return GENERIC_ERROR_MESSAGE


def load_tracker_summaries(data_dir: Path, model_name: str, now: datetime) -> list[LoadedTracker]:
    """Every valid tracker spec in the data folder with its report, sorted by name."""
    specs = list_tracker_specs(data_dir / TRACKERS_DIR_NAME)
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        return [load_tracker(connection, spec, model_name, now) for spec in specs]


def load_tracker_report(data_dir: Path, name: str, model_name: str, now: datetime) -> LoadedTracker | None:
    """The report of the tracker whose spec has this name, or None when there is none."""
    spec = next((spec for spec in list_tracker_specs(data_dir / TRACKERS_DIR_NAME) if spec.name == name), None)
    if spec is None:
        return None
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        return load_tracker(connection, spec, model_name, now)


def load_tracker(connection: sqlite3.Connection, spec: TrackerSpec, model_name: str, now: datetime) -> LoadedTracker:
    tracked = load_tracked_listings(connection, spec, fields_key(spec.fields, model_name))
    finished_times = [run.finished_at for run in latest_tracker_runs(connection, spec) if run.finished_at is not None]
    return LoadedTracker(price_range_report(spec, tracked, now), max(finished_times, default=None))
