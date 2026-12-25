"""Pull every listing of one Carousell category, with its details, and log what changed since the last run (Carousell
and SQLite I/O).

The ids are collected in price bands (`market.price_bands`): each band is counted first, a band whose count Carousell
caps is split, and a band with an exact count is walked by `market.harvest`. The count and the ids of each band are
kept side by side, so the result shows whether every listing was collected. Then each listing's detail is fetched and
stored in the detail cache; one stored recently is not fetched again, so a run that stopped can be run again and picks
up where it stopped. Listings that left the search are fetched too, to learn whether they were reserved, sold or
removed. At the end every checked listing is compared with what the last run knew (`market.listing_watch`, pure) and
the changes are stored. The client, the connection and the clock are injected.
"""

import logging
import sqlite3
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from carousearch import storage
from carousearch.carousell.client import CarousellClient
from carousearch.carousell.errors import CarousellHTTPError, CarousellSchemaError
from carousearch.carousell.parse import listing_status_code, parse_listing_detail_response
from carousearch.filters.schema import MAX_PAGE_SIZE
from carousearch.market.harvest import harvest
from carousearch.market.limits import HarvestLimits
from carousearch.market.listing_watch import (
    ListingEvent,
    ListingStatus,
    WatchedListing,
    classify_changes,
    deleted_observation,
    ids_to_fetch_again,
    ids_to_recheck,
    ids_with_another_price,
    next_watched_listing,
    observe_listing,
    status_from_code,
)
from carousearch.market.price_bands import (
    WHOLE_PRICE_RANGE,
    PriceBand,
    band_search_request,
    is_exact_total,
    split_price_band,
)

logger = logging.getLogger(__name__)

MAX_BAND_PAGES = 50  # HarvestLimits' ceiling; an exact band has under 1,000 listings, at most 21 pages of 48
MAX_CONSECUTIVE_DETAIL_FAILURES = 5

DetailProgress = Callable[[int, int], None]  # (details handled so far, details in all)


@dataclass(frozen=True)
class BandResult:
    band: PriceBand
    reported_total: int  # what Carousell said the band holds, asked just before the walk
    listing_ids: list[str]  # what the walk returned
    card_changed_ids: list[str]  # those whose search card changed since it was last stored


@dataclass(frozen=True)
class DetailCounts:
    fetched: int  # asked of Carousell in this run
    already_fresh: int  # stored within the allowed age, not asked again
    failed_ids: list[str]  # Carousell answered with an error (usually a listing removed mid-run)
    deleted_ids: list[str]  # answered as deleted; counted in `fetched`, nothing stored


@dataclass(frozen=True)
class CategoryScrape:
    category_id: str
    bands: list[BandResult]  # ordered by price
    listing_ids: list[str]  # every band's ids, in band order, each id once
    rechecked_ids: list[str]  # watched listings checked although they are out of the search
    details: DetailCounts
    events: list[ListingEvent]  # what changed since the last run


def scrape_category(
    client: CarousellClient,
    connection: sqlite3.Connection,
    category_id: str,
    detail_max_age: timedelta,
    clock: Callable[[], datetime],
    progress: DetailProgress | None = None,
) -> CategoryScrape:
    """Collect every listing id of the category, fetch and store the details of those listings and of the watched ones
    that left the search, then record what changed."""
    bands = collect_listing_ids(client, connection, category_id, clock)
    # A listing whose price changed mid-run can be in two bands; its first position is kept.
    listing_ids = list(dict.fromkeys(listing_id for result in bands for listing_id in result.listing_ids))
    card_changed_ids = [listing_id for result in bands for listing_id in result.card_changed_ids]
    watched = storage.load_watched_listings(connection, category_id)
    rechecked_ids = ids_to_recheck(watched, listing_ids)
    ids_to_check = listing_ids + rechecked_ids
    card_prices = {row.listing_id: row.price for row in storage.load_listing_rows(connection, listing_ids)}
    changed_ids = card_changed_ids + ids_with_another_price(watched, card_prices)
    always_fetch = ids_to_fetch_again(watched, listing_ids, changed_ids)
    details = fetch_details(client, connection, ids_to_check, detail_max_age, clock, progress, always_fetch)
    # A listing whose fetch failed was not checked: an older stored detail says nothing about it now.
    checked_ids = [listing_id for listing_id in ids_to_check if listing_id not in details.failed_ids]
    events = record_listing_changes(
        connection, category_id, watched, checked_ids, details.deleted_ids, listing_ids, clock
    )
    return CategoryScrape(
        category_id=category_id,
        bands=bands,
        listing_ids=listing_ids,
        rechecked_ids=rechecked_ids,
        details=details,
        events=events,
    )


def collect_listing_ids(
    client: CarousellClient, connection: sqlite3.Connection, category_id: str, clock: Callable[[], datetime]
) -> list[BandResult]:
    """Count, split and walk price bands until every band's count is exact. Ordered by price."""
    pending = [WHOLE_PRICE_RANGE]
    results: list[BandResult] = []
    while pending:
        band = pending.pop()
        count = client.search(band_search_request(category_id, band, page_size=1))
        if not is_exact_total(count.total_display):
            pending.extend(split_price_band(band))
            continue
        listing_ids: list[str] = []
        card_changed_ids: list[str] = []
        if count.total:
            request = band_search_request(category_id, band, MAX_PAGE_SIZE)
            # Never reuse an earlier run: the walk must be compared with the count taken just before it.
            outcome = harvest(
                client, connection, request, HarvestLimits(max_pages=MAX_BAND_PAGES), clock, reuse_within=None
            )
            listing_ids = outcome.listing_ids
            card_changed_ids = outcome.summary.changed_ids
        results.append(BandResult(band, count.total or 0, listing_ids, card_changed_ids))
    return sorted(results, key=lambda result: result.band.low)


def fetch_details(
    client: CarousellClient,
    connection: sqlite3.Connection,
    listing_ids: list[str],
    detail_max_age: timedelta,
    clock: Callable[[], datetime],
    progress: DetailProgress | None = None,
    always_fetch: Collection[str] = frozenset(),
) -> DetailCounts:
    """Fetch and store the detail of each listing that has no fresh stored one or is in `always_fetch`.

    A listing Carousell answers as deleted has no page to store; its id is returned in `deleted_ids`.
    A detail Carousell answers with an error is counted as failed and the next one is fetched;
    MAX_CONSECUTIVE_DETAIL_FAILURES in a row re-raise the last error. A block is never caught.
    """
    fetched = 0
    already_fresh = 0
    failed_ids: list[str] = []
    deleted_ids: list[str] = []
    consecutive_failures = 0
    for handled, listing_id in enumerate(listing_ids, start=1):
        if listing_id not in always_fetch and _has_fresh_detail(connection, listing_id, clock(), detail_max_age):
            already_fresh += 1
        else:
            try:
                raw = client.get_listing_raw(listing_id)
                is_deleted = status_from_code(listing_status_code(raw)) is ListingStatus.DELETED
                detail = None if is_deleted else parse_listing_detail_response(raw)
            except (CarousellHTTPError, CarousellSchemaError) as error:
                logger.warning("listing %s: no detail: %s", listing_id, error)
                failed_ids.append(listing_id)
                consecutive_failures += 1
                if consecutive_failures >= MAX_CONSECUTIVE_DETAIL_FAILURES:
                    raise
            else:
                if detail is None:
                    deleted_ids.append(listing_id)
                else:
                    storage.cache_listing_detail(connection, detail, clock())
                fetched += 1
                consecutive_failures = 0
        if progress is not None:
            progress(handled, len(listing_ids))
    return DetailCounts(
        fetched=fetched, already_fresh=already_fresh, failed_ids=failed_ids, deleted_ids=deleted_ids
    )


def record_listing_changes(
    connection: sqlite3.Connection,
    category_id: str,
    watched: Mapping[str, WatchedListing],
    checked_ids: Sequence[str],
    deleted_ids: Collection[str],
    ids_in_search: Collection[str],
    clock: Callable[[], datetime],
) -> list[ListingEvent]:
    """Compare each checked listing with what the watch knew, and store the new state, a version of every changed
    page and the events. One transaction; one `detected_at` (a single `clock()` call) for the whole run. A listing in
    `ids_in_search` still belongs to the category, whatever category its page names."""
    detected_at = clock()
    in_search = set(ids_in_search)
    run_events: list[ListingEvent] = []
    with connection:
        for listing_id in checked_ids:
            if listing_id in deleted_ids:
                detail = None
                observation = deleted_observation(listing_id)
            else:
                detail = storage.load_cached_listing_detail(connection, listing_id, detected_at, timedelta.max)
                if detail is None:  # never fetched successfully, so there is nothing to compare
                    continue
                observation = observe_listing(category_id, detail, listing_id in in_search)
            previous = watched.get(listing_id)
            events = classify_changes(category_id, previous, observation, detected_at)
            if events and detail is not None:
                storage.add_listing_version(connection, observation, detail, detected_at)
            storage.save_watched_listing(
                connection, next_watched_listing(category_id, previous, observation, detected_at)
            )
            run_events.extend(events)
        storage.add_listing_events(connection, run_events)
    return run_events


def _has_fresh_detail(
    connection: sqlite3.Connection, listing_id: str, now: datetime, detail_max_age: timedelta
) -> bool:
    return storage.load_cached_listing_detail(connection, listing_id, now, detail_max_age) is not None
