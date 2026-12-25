"""The price trackers' pages: GET /prices (one row per tracker spec in <data dir>/trackers) and GET /prices/{name} (a
tracker's price ranges; with three group fields an index of its first field's groups, and one group's ranges with
?group=) and GET /prices/{name}/excluded (the listings its keep rule set aside), from stored data only. GET /prices/{name}/job polls a tracker job; POST /prices (Add) and
POST /prices/{name}/refresh start one. The POSTs need the page's own HTMX header; the job itself is in
web/tracker_jobs.py. Thin: load in a worker thread, build the view, render. The loaders here do the SQLite and file
I/O.

The pages open their own short-lived database connection instead of the shared one: they are read-only and must not
wait for the one-call-at-a-time lock (`WebServices.turn`) that an Ask run or a tracker job holds for its whole run.
"""

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Form, Query, Request
from fastapi import Path as PathParameter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from carousearch import storage
from carousearch.config import DATABASE_FILE_NAME
from carousearch.market.facts import fields_key
from carousearch.market.price_ranges import (
    PriceRangeReport,
    TrackedListing,
    excluded_listings,
    group_report,
    has_group_index,
    listings_in_group,
    price_range_report,
)
from carousearch.market.tracker import load_tracked_listings, tracker_updated_at
from carousearch.market.tracker_spec import (
    TRACKERS_DIR_NAME,
    TrackerSpec,
    find_tracker_spec,
    list_tracker_specs,
    spec_name_for,
    tracker_spec_path,
)
from carousearch.web.price_view_models import (
    JOB_RUNNING_MESSAGE,
    NOT_IN_DEMO_MESSAGE,
    UNKNOWN_TEMPLATE_MESSAGE,
    UNKNOWN_TRACKER_MESSAGE,
    TrackerActions,
    excluded_page_view,
    group_url,
    month_label,
    new_title_problem,
    shown_job,
    tidy_title,
    tracker_actions,
    tracker_page_view,
    tracker_row,
    tracker_url,
)
from carousearch.web.routes import TEMPLATES, Services, refuse_unless_from_the_page
from carousearch.web.services import WebServices
from carousearch.web.tracker_jobs import start_add_job, start_refresh_job
from carousearch.web.view_models import GENERIC_ERROR_MESSAGE, ErrorMessage

logger = logging.getLogger(__name__)

router = APIRouter()

TrackerName = Annotated[str, PathParameter(pattern=r"^[a-z0-9-]{1,40}$")]


@dataclass(frozen=True)
class LoadedTracker:
    report: PriceRangeReport  # one group's report when a group was asked for and the spec has a group index
    updated_at: datetime | None  # when its listings were last collected; None when they never were
    spec: TrackerSpec  # the tracker's own spec, with all its group fields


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
    context = {"rows": rows, "actions": actions_for(services), "public_demo": services.public_demo}
    return TEMPLATES.TemplateResponse(request, "prices.html", context)


@router.post("/prices", response_class=HTMLResponse)
async def start_tracker_add(
    request: Request,
    services: Services,
    title: Annotated[str, Form()] = "",
    like: Annotated[str, Form(max_length=40)] = "",
) -> HTMLResponse:
    """Start a job that makes a tracker like `like` for `title`, and send the browser to the new tracker's page; a
    title whose name has a spec already goes to that page with no job. Refused: not from the page (403), public
    demo (403), off or no key (409), a bad title (422), an unknown template or one that watches a category (422),
    a job running (409)."""
    refusal = refuse_unless_from_the_page(request) or refuse_when_off(request, services)
    if refusal is not None:
        return refusal
    title = tidy_title(title)
    problem = new_title_problem(title)
    if problem is not None:
        return prices_message(request, problem, 422)
    name = spec_name_for(title)
    trackers_dir = services.data_dir / TRACKERS_DIR_NAME
    if tracker_spec_path(trackers_dir, name).exists():
        return go_to(tracker_url(name))
    template = await run_in_threadpool(find_tracker_spec, trackers_dir, like)
    if template is None or template.watched_category is not None:  # a new tracker copies its template's search
        return prices_message(request, UNKNOWN_TEMPLATE_MESSAGE, 422)
    refusal = refuse_while_a_job_runs(request, services)
    if refusal is not None:
        return refusal
    start_add_job(services, template, name, title)
    logger.info("Tracker %s: add started from %s", name, template.name)
    return go_to(tracker_url(name))


@router.get("/prices/{name}", response_class=HTMLResponse)
async def tracker_page(
    request: Request,
    services: Services,
    name: TrackerName,
    section: Annotated[str | None, Query(max_length=60)] = None,
    group: Annotated[str | None, Query(max_length=80)] = None,
) -> HTMLResponse:
    """One section of a tracker's price ranges: its chips, a range bar per bar group, and its posts. A tracker with
    three group fields shows the index of its first field's groups, or with `group` that group's page."""
    tracker: LoadedTracker | ErrorMessage | None = None
    if services.data_dir is not None:
        tracker = await load_in_thread(
            request, load_tracker_report, services.data_dir, name, services.tracker_model,
            services.screening.clock(), group,
        )
    if isinstance(tracker, ErrorMessage):
        return TEMPLATES.TemplateResponse(request, "price_tracker.html", {"error": tracker}, status_code=500)
    latest = services.tracker_jobs.latest_for(name)
    job = shown_job(latest)
    if tracker is None and job is None:
        context = {"error": UNKNOWN_TRACKER_MESSAGE}
        return TEMPLATES.TemplateResponse(request, "price_tracker.html", context, status_code=404)
    group_key = shown_group(tracker, group)
    title = tracker.spec.title if tracker is not None else latest.title
    context = {
        "title": title,
        "heading": f"{title} · {month_label(group_key)}" if group_key else title,
        "back_url": tracker_url(name) if group_key else "",
        "view": None if tracker is None else tracker_page_view(tracker.report, tracker.updated_at, section, group_key),
        "job": job,
        "actions": actions_for(services),
        "refresh_url": f"{tracker_url(name)}/refresh",
        "public_demo": services.public_demo,
    }
    return TEMPLATES.TemplateResponse(request, "price_tracker.html", context)


@router.get("/prices/{name}/excluded", response_class=HTMLResponse)
async def tracker_excluded_page(
    request: Request, services: Services, name: TrackerName,
    group: Annotated[str | None, Query(max_length=80)] = None,
) -> HTMLResponse:
    """The listings the tracker's keep rule set aside, with the value that set each aside; one group's with `group`."""
    loaded: tuple[TrackerSpec, list[TrackedListing]] | ErrorMessage | None = None
    if services.data_dir is not None:
        loaded = await load_in_thread(
            request, load_excluded_listings, services.data_dir, name, services.tracker_model, group
        )
    if isinstance(loaded, ErrorMessage):
        return TEMPLATES.TemplateResponse(request, "price_excluded.html", {"error": loaded}, status_code=500)
    if loaded is None:
        context = {"error": UNKNOWN_TRACKER_MESSAGE}
        return TEMPLATES.TemplateResponse(request, "price_excluded.html", context, status_code=404)
    spec, excluded = loaded
    group_key = group if group and has_group_index(spec) else None
    context = {
        "title": f"{spec.title} · {month_label(group_key)}" if group_key else spec.title,
        "back_url": group_url(name, group_key) if group_key else tracker_url(name),
        "view": excluded_page_view(spec, excluded),
    }
    return TEMPLATES.TemplateResponse(request, "price_excluded.html", context)


@router.get("/prices/{name}/job", response_class=HTMLResponse)
async def tracker_job_partial(request: Request, services: Services, name: TrackerName) -> HTMLResponse:
    """The job's progress while it runs, its failure once it fails; otherwise (done, or no job) an empty answer that
    reloads the page."""
    job = shown_job(services.tracker_jobs.latest_for(name))
    if job is None:
        return reload_page()
    return TEMPLATES.TemplateResponse(request, "partials/tracker_job.html", {"job": job})


@router.post("/prices/{name}/refresh", response_class=HTMLResponse)
async def start_tracker_refresh(request: Request, services: Services, name: TrackerName) -> HTMLResponse:
    """Refresh an existing tracker in the background and send the browser to its page. Refused: not from the page
    (403), public demo (403), off or no key (409), a job running (409), no such tracker (404)."""
    refusal = (
        refuse_unless_from_the_page(request)
        or refuse_when_off(request, services)
        or refuse_while_a_job_runs(request, services)
    )
    if refusal is not None:
        return refusal
    spec = await run_in_threadpool(find_tracker_spec, services.data_dir / TRACKERS_DIR_NAME, name)
    if spec is None:
        return prices_message(request, UNKNOWN_TRACKER_MESSAGE, 404)
    start_refresh_job(services, spec)
    logger.info("Tracker %s: refresh started", name)
    return go_to(tracker_url(name))


def shown_group(tracker: LoadedTracker | None, group: str | None) -> str | None:
    """The group asked for when the tracker has a group index; None otherwise and for an empty group."""
    if tracker is None or not group or not has_group_index(tracker.spec):
        return None
    return group


def actions_for(services: WebServices) -> TrackerActions:
    return tracker_actions(services.public_demo, services.data_dir is not None, services.tracker_missing_key)


def refuse_when_off(request: Request, services: WebServices) -> HTMLResponse | None:
    """A refusal when Add and Refresh are off: 403 with NOT_IN_DEMO_MESSAGE in public demo mode, else 409 with the
    reason."""
    actions = actions_for(services)
    if actions.enabled:
        return None
    if services.public_demo:
        return prices_message(request, NOT_IN_DEMO_MESSAGE, 403)
    return prices_message(request, ErrorMessage(actions.note), 409)


def refuse_while_a_job_runs(request: Request, services: WebServices) -> HTMLResponse | None:
    """409 with JOB_RUNNING_MESSAGE while a tracker job runs."""
    if services.tracker_jobs.active() is None:
        return None
    return prices_message(request, JOB_RUNNING_MESSAGE, 409)


def prices_message(request: Request, error: ErrorMessage, status_code: int) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(request, "partials/error.html", {"error": error}, status_code=status_code)


def go_to(url: str) -> HTMLResponse:
    """Send the page's browser to `url`: htmx follows the HX-Redirect header."""
    return HTMLResponse("", headers={"HX-Redirect": url})


def reload_page() -> HTMLResponse:
    return HTMLResponse("", headers={"HX-Refresh": "true"})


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


def load_tracker_report(
    data_dir: Path, name: str, model_name: str, now: datetime, group_key: str | None = None
) -> LoadedTracker | None:
    """The report of the tracker whose spec has this name, or None when there is none; one group's report when the
    spec has a group index and a group is given."""
    spec = find_tracker_spec(data_dir / TRACKERS_DIR_NAME, name)
    if spec is None:
        return None
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        return load_tracker(connection, spec, model_name, now, group_key)


def load_tracker(
    connection: sqlite3.Connection, spec: TrackerSpec, model_name: str, now: datetime, group_key: str | None = None
) -> LoadedTracker:
    tracked = load_tracked(connection, spec, model_name)
    if group_key and has_group_index(spec):
        report = group_report(spec, tracked, group_key, now)
    else:
        report = price_range_report(spec, tracked, now)
    return LoadedTracker(report, tracker_updated_at(connection, spec), spec)


def load_excluded_listings(
    data_dir: Path, name: str, model_name: str, group_key: str | None = None
) -> tuple[TrackerSpec, list[TrackedListing]] | None:
    """The spec of the tracker with this name and the listings its keep rule set aside, one group's when the spec has
    a group index and a group is given; None when there is no such tracker."""
    spec = find_tracker_spec(data_dir / TRACKERS_DIR_NAME, name)
    if spec is None:
        return None
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        tracked = load_tracked(connection, spec, model_name)
    if group_key and has_group_index(spec):
        tracked = listings_in_group(spec, tracked, group_key)
    return spec, excluded_listings(spec, tracked)


def load_tracked(connection: sqlite3.Connection, spec: TrackerSpec, model_name: str) -> list[TrackedListing]:
    """The tracker's listings with their facts as read by `model_name`."""
    return load_tracked_listings(connection, spec, fields_key(spec.fields, model_name))
