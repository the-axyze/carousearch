"""Pull every listing of one Carousell category, with its details (Carousell and SQLite I/O).

The ids are collected in price bands (`market.price_bands`): each band is counted first, a band whose count Carousell
caps is split, and a band with an exact count is walked by `market.harvest`. The count and the ids of each band are
kept side by side, so the result shows whether every listing was collected. Then each listing's detail is fetched and
stored in the detail cache; one stored recently is not fetched again, so a run that stopped can be run again and picks
up where it stopped. The client, the connection and the clock are injected.
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from carousearch import storage
from carousearch.carousell.client import CarousellClient
from carousearch.carousell.errors import CarousellHTTPError, CarousellSchemaError
from carousearch.filters.schema import MAX_PAGE_SIZE
from carousearch.market.harvest import harvest
from carousearch.market.limits import HarvestLimits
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


@dataclass(frozen=True)
class DetailCounts:
    fetched: int  # asked of Carousell in this run
    already_fresh: int  # stored within the allowed age, not asked again
    failed_ids: list[str]  # Carousell answered with an error (usually a listing removed mid-run)


@dataclass(frozen=True)
class CategoryScrape:
    category_id: str
    bands: list[BandResult]  # ordered by price
    listing_ids: list[str]  # every band's ids, in band order, each id once
    details: DetailCounts


def scrape_category(
    client: CarousellClient,
    connection: sqlite3.Connection,
    category_id: str,
    detail_max_age: timedelta,
    clock: Callable[[], datetime],
    progress: DetailProgress | None = None,
) -> CategoryScrape:
    """Collect every listing id of the category, then fetch and store every listing's detail."""
    bands = collect_listing_ids(client, connection, category_id, clock)
    # A listing whose price changed mid-run can be in two bands; its first position is kept.
    listing_ids = list(dict.fromkeys(listing_id for result in bands for listing_id in result.listing_ids))
    details = fetch_details(client, connection, listing_ids, detail_max_age, clock, progress)
    return CategoryScrape(category_id=category_id, bands=bands, listing_ids=listing_ids, details=details)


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
        if count.total:
            request = band_search_request(category_id, band, MAX_PAGE_SIZE)
            # Never reuse an earlier run: the walk must be compared with the count taken just before it.
            outcome = harvest(
                client, connection, request, HarvestLimits(max_pages=MAX_BAND_PAGES), clock, reuse_within=None
            )
            listing_ids = outcome.listing_ids
        results.append(BandResult(band=band, reported_total=count.total or 0, listing_ids=listing_ids))
    return sorted(results, key=lambda result: result.band.low)


def fetch_details(
    client: CarousellClient,
    connection: sqlite3.Connection,
    listing_ids: list[str],
    detail_max_age: timedelta,
    clock: Callable[[], datetime],
    progress: DetailProgress | None = None,
) -> DetailCounts:
    """Fetch and store the detail of each listing that has no fresh stored one.

    A detail Carousell answers with an error is counted as failed and the next one is fetched;
    MAX_CONSECUTIVE_DETAIL_FAILURES in a row re-raise the last error. A block is never caught.
    """
    fetched = 0
    already_fresh = 0
    failed_ids: list[str] = []
    consecutive_failures = 0
    for handled, listing_id in enumerate(listing_ids, start=1):
        if storage.load_cached_listing_detail(connection, listing_id, clock(), detail_max_age) is not None:
            already_fresh += 1
        else:
            try:
                detail = client.get_listing(listing_id)
            except (CarousellHTTPError, CarousellSchemaError) as error:
                logger.warning("listing %s: no detail: %s", listing_id, error)
                failed_ids.append(listing_id)
                consecutive_failures += 1
                if consecutive_failures >= MAX_CONSECUTIVE_DETAIL_FAILURES:
                    raise
            else:
                storage.cache_listing_detail(connection, detail, clock())
                fetched += 1
                consecutive_failures = 0
        if progress is not None:
            progress(handled, len(listing_ids))
    return DetailCounts(fetched=fetched, already_fresh=already_fresh, failed_ids=failed_ids)
