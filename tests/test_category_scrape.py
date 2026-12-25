"""Category scrape tests: queued answers through FakeCarousell, a temporary SQLite database, a fixed clock."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from carousearch import storage
from carousearch.carousell.errors import CarousellBlockedError, CarousellHTTPError
from carousearch.filters.payload import SORT_CODES, price_filter
from carousearch.filters.schema import MAX_PAGE_SIZE, SortOrder
from carousearch.market.category_scrape import (
    MAX_CONSECUTIVE_DETAIL_FAILURES,
    BandResult,
    collect_listing_ids,
    fetch_details,
    scrape_category,
)
from carousearch.market.price_bands import WHOLE_PRICE_RANGE, PriceBand

from fake_carousell import FakeCarousell
from scrape_examples import blocked_responses, capped_count_response, count_response, detail_response, walk_response

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
CATEGORY_ID = "1234"
ONE_DAY = timedelta(hours=24)


def clock() -> datetime:
    return NOW


def not_found() -> httpx.Response:
    return httpx.Response(404, text="not found")


def request_bodies(carousell: FakeCarousell) -> list[dict]:
    return [json.loads(request.content) for request in carousell.api_requests]


def price_filters(body: dict) -> list[dict]:
    return [search_filter for search_filter in body["filters"] if search_filter["fieldName"] == "price"]


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "test.db")
    yield database
    database.close()


# --- collect_listing_ids -------------------------------------------------------------


def test_a_category_with_an_exact_count_is_walked_as_one_band(connection):
    carousell = FakeCarousell(api_responses=[count_response(3), walk_response(["1", "2", "3"])])

    results = collect_listing_ids(carousell.client(), connection, CATEGORY_ID, clock)

    assert results == [BandResult(WHOLE_PRICE_RANGE, 3, ["1", "2", "3"])]
    bodies = request_bodies(carousell)
    assert [body["count"] for body in bodies] == [1, MAX_PAGE_SIZE]
    assert [price_filters(body) for body in bodies] == [[], []]
    assert bodies[1]["sortParam"] == {"fieldName": SORT_CODES[SortOrder.PRICE_LOW_TO_HIGH]}


def test_a_capped_count_splits_the_band_and_walks_both_halves(connection):
    carousell = FakeCarousell(
        api_responses=[
            capped_count_response(),
            count_response(1), walk_response(["9"]),  # the upper half is taken first
            count_response(2), walk_response(["1", "2"]),
        ]
    )

    results = collect_listing_ids(carousell.client(), connection, CATEGORY_ID, clock)

    assert results == [BandResult(PriceBand(0, 1000), 2, ["1", "2"]), BandResult(PriceBand(1000, None), 1, ["9"])]
    from_1000 = price_filter(1000, None)
    below_1000 = price_filter(None, 999.99)
    assert [(body["count"], price_filters(body)) for body in request_bodies(carousell)] == [
        (1, []),
        (1, [from_1000]), (MAX_PAGE_SIZE, [from_1000]),
        (1, [below_1000]), (MAX_PAGE_SIZE, [below_1000]),
    ]


def test_an_empty_band_is_not_walked(connection):
    carousell = FakeCarousell(api_responses=[count_response(0)])

    results = collect_listing_ids(carousell.client(), connection, CATEGORY_ID, clock)

    assert results == [BandResult(WHOLE_PRICE_RANGE, 0, [])]
    assert len(carousell.api_requests) == 1


# --- fetch_details ---------------------------------------------------------------------


def test_each_detail_is_fetched_and_stored(connection):
    carousell = FakeCarousell(api_responses=[detail_response("1"), detail_response("2")])
    reported: list[tuple[int, int]] = []

    def record_progress(handled: int, total: int) -> None:
        reported.append((handled, total))

    counts = fetch_details(carousell.client(), connection, ["1", "2"], ONE_DAY, clock, record_progress)

    assert (counts.fetched, counts.already_fresh, counts.failed_ids) == (2, 0, [])
    for listing_id in ["1", "2"]:
        stored = storage.load_cached_listing_detail(connection, listing_id, NOW, ONE_DAY)
        assert stored is not None and stored.id == listing_id
    assert reported == [(1, 2), (2, 2)]


def test_only_a_detail_older_than_the_allowed_age_is_fetched_again(connection):
    fetch_details(FakeCarousell([detail_response("1")]).client(), connection, ["1"], ONE_DAY, clock)
    carousell = FakeCarousell(api_responses=[detail_response("1")])

    within_a_day = fetch_details(carousell.client(), connection, ["1"], ONE_DAY, lambda: NOW + timedelta(hours=23))
    assert (within_a_day.fetched, within_a_day.already_fresh) == (0, 1)
    assert carousell.api_requests == []

    after_a_day = fetch_details(carousell.client(), connection, ["1"], ONE_DAY, lambda: NOW + timedelta(hours=25))
    assert (after_a_day.fetched, after_a_day.already_fresh) == (1, 0)
    assert len(carousell.api_requests) == 1


def test_a_missing_listing_is_counted_as_failed_and_the_next_one_is_fetched(connection):
    carousell = FakeCarousell(api_responses=[not_found(), detail_response("2")])
    reported: list[tuple[int, int]] = []

    def record_progress(handled: int, total: int) -> None:
        reported.append((handled, total))

    counts = fetch_details(carousell.client(), connection, ["1", "2"], ONE_DAY, clock, record_progress)

    assert (counts.fetched, counts.failed_ids) == (1, ["1"])
    assert reported == [(1, 2), (2, 2)]


def test_failures_in_a_row_stop_the_run(connection):
    listing_ids = [str(number) for number in range(1, 9)]
    carousell = FakeCarousell(api_responses=[not_found() for _ in listing_ids])

    with pytest.raises(CarousellHTTPError):
        fetch_details(carousell.client(), connection, listing_ids, ONE_DAY, clock)

    assert len(carousell.api_requests) == MAX_CONSECUTIVE_DETAIL_FAILURES


def test_a_fetched_detail_resets_the_failure_streak(connection):
    failures = MAX_CONSECUTIVE_DETAIL_FAILURES - 1
    listing_ids = [str(number) for number in range(1, 2 * failures + 2)]
    fetched_id = listing_ids[failures]
    failing_details = [not_found() for _ in range(failures)]
    carousell = FakeCarousell(api_responses=[*failing_details, detail_response(fetched_id), *failing_details])

    counts = fetch_details(carousell.client(), connection, listing_ids, ONE_DAY, clock)

    assert counts.fetched == 1
    assert len(counts.failed_ids) == 2 * failures


def test_a_block_stops_the_run_at_once(connection):
    carousell = FakeCarousell(api_responses=blocked_responses())

    with pytest.raises(CarousellBlockedError):
        fetch_details(carousell.client(), connection, ["1", "2"], ONE_DAY, clock)

    assert {request.url.path for request in carousell.api_requests} == {"/ds/listing-detail/3.1/listings/1/detail/"}


# --- scrape_category -------------------------------------------------------------------


def test_a_scrape_joins_the_bands_and_lists_a_repeated_id_once(connection):
    carousell = FakeCarousell(
        api_responses=[
            capped_count_response(),
            count_response(2), walk_response(["2", "3"]),
            count_response(2), walk_response(["1", "2"]),
            detail_response("1"), detail_response("2"), detail_response("3"),
        ]
    )

    scrape = scrape_category(carousell.client(), connection, CATEGORY_ID, ONE_DAY, clock)

    assert scrape.category_id == CATEGORY_ID
    assert [result.band for result in scrape.bands] == [PriceBand(0, 1000), PriceBand(1000, None)]
    assert scrape.listing_ids == ["1", "2", "3"]
    assert scrape.details.fetched == 3
