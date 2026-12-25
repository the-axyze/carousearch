"""Refresh a price tracker and load what it has stored (Carousell, worker model and SQLite I/O).

`refresh_tracker` harvests the spec's searches, fetches the page of each listing whose facts are missing or older
than its last change, has the worker model read the spec's fields from it, and stores the facts. Pages that fail and
listings beyond `max_new_details` are left for the next refresh. For a spec with a `watched_category` it reads the
category's open listings from the pages `carousearch scrape` stored instead, with no Carousell request.
`load_tracked_listings` reads the latest harvest of each search, or the watched category's open listings, and the
stored facts, with no Carousell request and no model call. The pure parts are in market/facts.py.
"""

import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain
from typing import Any, Protocol

from carousearch import storage
from carousearch.agent.extraction import FieldSpec
from carousearch.agent.judging import LISTINGS_PER_MODEL_CALL, batched
from carousearch.carousell.client import CarousellClient
from carousearch.carousell.errors import CarousellBlockedError, CarousellError
from carousearch.market.facts import (
    fields_key,
    listings_needing_facts,
    tracked_listing_block,
    typed_facts,
    watched_listings_needing_facts,
)
from carousearch.market.harvest import DEFAULT_REUSE_WINDOW, harvest
from carousearch.market.hashing import search_request_hash
from carousearch.market.listing_watch import ListingStatus
from carousearch.market.price_ranges import TrackedListing
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.screening.store import DEFAULT_DETAIL_MAX_AGE
from carousearch.storage import HarvestRun

logger = logging.getLogger(__name__)

MAX_DETAIL_ERRORS = 3  # listing pages that fail in one refresh before the fetching stops

ReadProgress = Callable[[int, int], None]  # (listing pages done, listing pages to read); it may raise to stop


class FactExtractor(Protocol):  # agent.worker.WorkerJudge satisfies it
    model_name: str

    async def extract_fields(self, specs: Sequence[FieldSpec], listing_blocks: Sequence[str]) -> list[dict[str, Any]]:
        ...


@dataclass(frozen=True)
class TrackerRefresh:
    run_ids: list[int]
    listing_ids: list[str]  # the union of the runs, first occurrence first
    details_fetched: int  # listing pages requested from Carousell (fresh cached pages are not counted)
    facts_saved: int
    failed_listing_ids: list[str]  # page or model failed, or the model left it out; read again on the next refresh
    waiting_listing_ids: list[str]  # beyond max_new_details; read on the next refresh


@dataclass(frozen=True)
class FetchedDescriptions:
    descriptions: dict[str, str | None]  # by listing id, in the order fetched
    pages_requested: int  # listing pages requested from Carousell (fresh cached pages are not counted)
    failed_listing_ids: list[str]  # the page could not be fetched
    not_fetched_listing_ids: list[str]  # not tried because MAX_DETAIL_ERRORS pages failed first


async def refresh_tracker(
    client: CarousellClient,
    connection: sqlite3.Connection,
    spec: TrackerSpec,
    extractor: FactExtractor,
    clock: Callable[[], datetime],
    reuse_within: timedelta | None = DEFAULT_REUSE_WINDOW,
    progress: ReadProgress | None = None,
) -> TrackerRefresh:
    """Harvest, fetch the pages of the listings that need reading, read their facts and store them.

    A blocked Carousell request stops everything at once (CarousellBlockedError propagates). `progress`, if given, is
    called before each listing page; whatever it raises stops the refresh.
    """
    if spec.watched_category is not None:
        return await refresh_watched_tracker(connection, spec, extractor, clock, progress)
    run_ids, listing_ids = harvest_searches(client, connection, spec, clock, reuse_within)
    rows = storage.load_listing_rows(connection, listing_ids)
    key = fields_key(spec.fields, extractor.model_name)
    needing = listings_needing_facts(rows, storage.load_listing_facts(connection, key, listing_ids))
    to_read, waiting = needing[: spec.max_new_details], needing[spec.max_new_details :]

    fetched = fetch_descriptions(client, connection, to_read, clock, progress)
    rows_by_id = {row.listing_id: row for row in rows}
    blocks = {
        listing_id: tracked_listing_block(rows_by_id[listing_id], text)
        for listing_id, text in fetched.descriptions.items()
    }
    facts_saved, failed_batches = await read_and_save_facts(connection, spec, extractor, key, blocks, clock)

    return TrackerRefresh(
        run_ids=run_ids,
        listing_ids=listing_ids,
        details_fetched=fetched.pages_requested,
        facts_saved=facts_saved,
        failed_listing_ids=fetched.failed_listing_ids + failed_batches,
        waiting_listing_ids=fetched.not_fetched_listing_ids + waiting,
    )


async def refresh_watched_tracker(
    connection: sqlite3.Connection,
    spec: TrackerSpec,
    extractor: FactExtractor,
    clock: Callable[[], datetime],
    progress: ReadProgress | None = None,
) -> TrackerRefresh:
    """Read the facts of the watched category's open listings that need it, from their stored pages. No Carousell
    request: `run_ids` is empty and `details_fetched` 0. A listing with no stored page is in `failed_listing_ids`."""
    assert spec.watched_category is not None, "refresh_tracker calls this only for a watched category"
    listing_ids = watched_listing_ids(connection, spec.watched_category)
    rows_by_id = {row.listing_id: row for row in storage.load_listing_rows(connection, listing_ids)}
    key = fields_key(spec.fields, extractor.model_name)
    needing = watched_listings_needing_facts(
        listing_ids,
        storage.load_listing_facts(connection, key, listing_ids),
        storage.load_latest_version_times(connection, listing_ids),
    )

    blocks: dict[str, str] = {}
    without_page: list[str] = []
    for index, listing_id in enumerate(needing):
        if progress is not None:
            progress(index, len(needing))
        detail = storage.load_cached_listing_detail(connection, listing_id, clock(), timedelta.max)
        if detail is None or listing_id not in rows_by_id:
            without_page.append(listing_id)
            continue
        blocks[listing_id] = tracked_listing_block(rows_by_id[listing_id], detail.description)
    facts_saved, failed_batches = await read_and_save_facts(connection, spec, extractor, key, blocks, clock)

    return TrackerRefresh(
        run_ids=[],
        listing_ids=listing_ids,
        details_fetched=0,
        facts_saved=facts_saved,
        failed_listing_ids=without_page + failed_batches,
        waiting_listing_ids=[],
    )


def watched_listing_ids(connection: sqlite3.Connection, category_id: str) -> list[str]:
    """The watched listings of the category whose status is open, sorted."""
    watched = storage.load_watched_listings(connection, category_id)
    return sorted(listing_id for listing_id, listing in watched.items() if listing.status is ListingStatus.OPEN)


def harvest_searches(
    client: CarousellClient,
    connection: sqlite3.Connection,
    spec: TrackerSpec,
    clock: Callable[[], datetime],
    reuse_within: timedelta | None,
) -> tuple[list[int], list[str]]:
    """Harvest every search of the spec: the run ids and the union of their listing ids, first occurrence first."""
    run_ids: list[int] = []
    listing_ids: dict[str, None] = {}  # insertion-ordered set
    for request in spec.searches:
        outcome = harvest(client, connection, request, spec.limits, clock, reuse_within)
        run_ids.append(outcome.run_id)
        listing_ids.update(dict.fromkeys(outcome.listing_ids))
    return run_ids, list(listing_ids)


def fetch_descriptions(
    client: CarousellClient,
    connection: sqlite3.Connection,
    listing_ids: Sequence[str],
    clock: Callable[[], datetime],
    progress: ReadProgress | None = None,
) -> FetchedDescriptions:
    """Each listing's description from a fresh cached page or from Carousell, in order, until `MAX_DETAIL_ERRORS`
    pages have failed."""
    descriptions: dict[str, str | None] = {}
    pages_requested = 0
    failed: list[str] = []
    for index, listing_id in enumerate(listing_ids):
        if len(failed) >= MAX_DETAIL_ERRORS:
            return FetchedDescriptions(descriptions, pages_requested, failed, list(listing_ids[index:]))
        if progress is not None:
            progress(index, len(listing_ids))
        now = clock()
        detail = storage.load_cached_listing_detail(connection, listing_id, now, DEFAULT_DETAIL_MAX_AGE)
        if detail is None:
            pages_requested += 1
            try:
                detail = client.get_listing(listing_id)
            except CarousellBlockedError:
                raise
            except CarousellError as error:
                logger.warning("Listing %s: its page could not be fetched: %s", listing_id, error)
                failed.append(listing_id)
                continue
            storage.cache_listing_detail(connection, detail, now)
        descriptions[listing_id] = detail.description
    return FetchedDescriptions(descriptions, pages_requested, failed, [])


async def read_and_save_facts(
    connection: sqlite3.Connection,
    spec: TrackerSpec,
    extractor: FactExtractor,
    key: str,
    blocks: dict[str, str],
    clock: Callable[[], datetime],
) -> tuple[int, list[str]]:
    """Read the spec's fields from each listing block in batches and store them: the number of listings saved and
    the listings not saved (their batch failed, or the model left them out of its answer), to read again on the next
    refresh. A listing the model answers with every field null is saved."""
    from pydantic_ai.exceptions import AgentRunError  # Imported here so loading a report does not pay for Pydantic AI

    saved = 0
    failed: list[str] = []
    for batch in batched(list(blocks), LISTINGS_PER_MODEL_CALL):
        try:
            answer_rows = await extractor.extract_fields(spec.fields, [blocks[listing_id] for listing_id in batch])
        except AgentRunError as error:
            logger.warning("The worker model failed on a batch of %d listings: %s", len(batch), error)
            failed += batch
            continue
        answers_by_id = {str(row.get("listing_id")): row for row in answer_rows}
        extracted_at = clock()
        for listing_id in batch:
            if listing_id not in answers_by_id:
                failed.append(listing_id)
                continue
            facts = typed_facts(spec.fields, answers_by_id[listing_id])
            storage.save_listing_facts(connection, key, listing_id, facts, extracted_at)
            saved += 1
    return saved, failed


def load_tracked_listings(connection: sqlite3.Connection, spec: TrackerSpec, key: str) -> list[TrackedListing]:
    """The listings of each search's latest finished harvest, or the open listings of the watched category, each with
    its facts stored under `key` (fields_key) or None. No Carousell request, no model call."""
    if spec.watched_category is not None:
        listing_ids = watched_listing_ids(connection, spec.watched_category)
    else:
        run_listing_ids = [
            storage.load_run_listing_ids(connection, run.id) for run in latest_tracker_runs(connection, spec)
        ]
        listing_ids = list(dict.fromkeys(chain.from_iterable(run_listing_ids)))  # each once, first occurrence first
    rows = storage.load_listing_rows(connection, listing_ids)
    facts = storage.load_listing_facts(connection, key, listing_ids)
    return [TrackedListing(row, facts[row.listing_id].facts if row.listing_id in facts else None) for row in rows]


def tracker_updated_at(connection: sqlite3.Connection, spec: TrackerSpec) -> datetime | None:
    """When the tracker's listings were last collected: the latest finish of its searches' harvests, or for a watched
    tracker the latest `last_checked_at` of its category's watched listings; None when there is neither."""
    if spec.watched_category is not None:
        watched = storage.load_watched_listings(connection, spec.watched_category)
        return max((listing.last_checked_at for listing in watched.values()), default=None)
    finished_times = [run.finished_at for run in latest_tracker_runs(connection, spec) if run.finished_at is not None]
    return max(finished_times, default=None)


def latest_tracker_runs(connection: sqlite3.Connection, spec: TrackerSpec) -> list[HarvestRun]:
    """The latest finished harvest of each search that has one, found by the request as `harvest` normalises it."""
    runs: list[HarvestRun] = []
    for request in spec.searches:
        normalised = request.model_copy(update={"page_cursor": None, "page_size": spec.limits.page_size})
        run = storage.find_latest_finished_run(connection, search_request_hash(normalised))
        if run is not None:
            runs.append(run)
    return runs
