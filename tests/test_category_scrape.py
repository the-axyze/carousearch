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
    CategoryScrape,
    collect_listing_ids,
    fetch_details,
    record_listing_changes,
    scrape_category,
)
from carousearch.market.listing_watch import ChangeKind, ListingStatus, WatchedListing
from carousearch.market.price_bands import WHOLE_PRICE_RANGE, PriceBand

from fake_carousell import FakeCarousell
from scrape_examples import (
    CATEGORY_ID,
    blocked_responses,
    capped_count_response,
    count_response,
    deleted_detail_response,
    detail_response,
    walk_response,
)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
ONE_DAY = timedelta(hours=24)


def clock() -> datetime:
    return NOW


def not_found() -> httpx.Response:
    return httpx.Response(404, text="not found")


def request_bodies(carousell: FakeCarousell) -> list[dict]:
    return [json.loads(request.content) for request in carousell.api_requests]


def price_filters(body: dict) -> list[dict]:
    return [search_filter for search_filter in body["filters"] if search_filter["fieldName"] == "price"]


def fetched_detail_ids(carousell: FakeCarousell) -> list[str]:
    paths = [request.url.path for request in carousell.api_requests]
    return [path.split("/")[-3] for path in paths if path.startswith("/ds/listing-detail/")]


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "test.db")
    yield database
    database.close()


# --- collect_listing_ids -------------------------------------------------------------


def test_a_category_with_an_exact_count_is_walked_as_one_band(connection):
    carousell = FakeCarousell(api_responses=[count_response(3), walk_response(["1", "2", "3"])])

    results = collect_listing_ids(carousell.client(), connection, CATEGORY_ID, clock)

    assert results == [BandResult(WHOLE_PRICE_RANGE, 3, ["1", "2", "3"], [])]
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

    assert results == [
        BandResult(PriceBand(0, 1000), 2, ["1", "2"], []), BandResult(PriceBand(1000, None), 1, ["9"], []),
    ]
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

    assert results == [BandResult(WHOLE_PRICE_RANGE, 0, [], [])]
    assert len(carousell.api_requests) == 1


def test_a_band_names_the_listings_whose_card_changed(connection):
    first = FakeCarousell(api_responses=[count_response(1), walk_response(["1"])])
    collect_listing_ids(first.client(), connection, CATEGORY_ID, clock)
    second = FakeCarousell(api_responses=[count_response(1), walk_response(["1"], card_price="S$1")])

    [result] = collect_listing_ids(second.client(), connection, CATEGORY_ID, clock)

    assert result.card_changed_ids == ["1"]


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


def test_a_listing_to_always_fetch_is_fetched_although_its_detail_is_fresh(connection):
    fetch_details(
        FakeCarousell([detail_response("1"), detail_response("2")]).client(), connection, ["1", "2"], ONE_DAY, clock
    )
    carousell = FakeCarousell(api_responses=[detail_response("2")])

    counts = fetch_details(carousell.client(), connection, ["1", "2"], ONE_DAY, clock, always_fetch={"2"})

    assert (counts.fetched, counts.already_fresh) == (1, 1)
    assert fetched_detail_ids(carousell) == ["2"]


def test_a_deleted_listing_is_counted_as_fetched_and_not_stored(connection):
    carousell = FakeCarousell(api_responses=[deleted_detail_response()])

    counts = fetch_details(carousell.client(), connection, ["1"], ONE_DAY, clock)

    assert (counts.fetched, counts.failed_ids, counts.deleted_ids) == (1, [], ["1"])
    assert connection.execute("SELECT COUNT(*) FROM listing_detail_cache").fetchone() == (0,)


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
    assert scrape.rechecked_ids == []


# --- the watch: what a scrape records -----------------------------------------------------


def scrape_search(
    connection, ids_in_search: list[str], details: list[httpx.Response], days: float = 0, card_price: str = "S$579"
) -> tuple[CategoryScrape, list[str]]:
    """One scrape, `days` after NOW, of a category whose search holds `ids_in_search`. Returns the scrape and the ids
    whose detail was requested. Stored details stay fresh for a week."""
    walk = [walk_response(ids_in_search, card_price)] if ids_in_search else []
    carousell = FakeCarousell(api_responses=[count_response(len(ids_in_search)), *walk, *details])
    scrape = scrape_category(
        carousell.client(), connection, CATEGORY_ID, timedelta(days=7), lambda: NOW + timedelta(days=days)
    )
    assert carousell.api_responses == []
    return scrape, fetched_detail_ids(carousell)


def change_values(scrape: CategoryScrape) -> list[tuple]:
    return [(event.listing_id, event.kind, event.old_value, event.new_value) for event in scrape.events]


def watched_listing(connection, listing_id: str) -> WatchedListing:
    return storage.load_watched_listings(connection, CATEGORY_ID)[listing_id]


def version_count(connection, listing_id: str) -> int:
    query = "SELECT COUNT(*) FROM listing_versions WHERE listing_id = ?"
    return connection.execute(query, (listing_id,)).fetchone()[0]


def test_a_first_run_logs_every_listing_as_new(connection):
    scrape, _ = scrape_search(connection, ["1", "2"], [detail_response("1"), detail_response("2")])

    assert change_values(scrape) == [("1", ChangeKind.NEW, None, "open"), ("2", ChangeKind.NEW, None, "open")]
    assert {event.detected_at for event in scrape.events} == {NOW}
    assert storage.load_latest_listing_events(connection, CATEGORY_ID) == scrape.events
    assert [version_count(connection, listing_id) for listing_id in ["1", "2"]] == [1, 1]
    watched = watched_listing(connection, "1")
    assert (watched.status, watched.price, watched.first_seen_at) == (ListingStatus.OPEN, 579.0, NOW)


def test_a_second_run_without_changes_logs_nothing(connection):
    scrape_search(connection, ["1"], [detail_response("1")])

    scrape, fetched_ids = scrape_search(connection, ["1"], [], days=1)

    assert (scrape.events, fetched_ids) == ([], [])
    assert version_count(connection, "1") == 1
    watched = watched_listing(connection, "1")
    assert (watched.first_seen_at, watched.last_checked_at) == (NOW, NOW + timedelta(days=1))


def test_a_listing_that_left_the_search_is_checked_and_found_sold(connection):
    scrape_search(connection, ["1", "2"], [detail_response("1"), detail_response("2")])

    scrape, fetched_ids = scrape_search(connection, ["1"], [detail_response("2", status="S")], days=1)

    assert fetched_ids == ["2"]
    assert (scrape.listing_ids, scrape.rechecked_ids) == (["1"], ["2"])
    assert change_values(scrape) == [("2", ChangeKind.STATUS_CHANGED, "open", "sold")]
    assert version_count(connection, "2") == 2


def test_a_deleted_listing_keeps_its_price_and_gets_no_version(connection):
    scrape_search(connection, ["1"], [detail_response("1", price="8000.00")], card_price="S$8,000")

    scrape, _ = scrape_search(connection, [], [deleted_detail_response()], days=1)

    assert scrape.details.deleted_ids == ["1"]
    assert change_values(scrape) == [("1", ChangeKind.STATUS_CHANGED, "open", "deleted")]
    assert version_count(connection, "1") == 1
    watched = watched_listing(connection, "1")
    assert (watched.status, watched.price) == (ListingStatus.DELETED, 8000.0)


def test_a_sold_listing_is_not_checked_again(connection):
    scrape_search(connection, ["1"], [detail_response("1")])
    scrape_search(connection, [], [detail_response("1", status="S")], days=1)

    scrape, fetched_ids = scrape_search(connection, [], [], days=2)

    assert (scrape.rechecked_ids, fetched_ids, scrape.events) == ([], [], [])


def test_a_reserved_listing_is_checked_every_run_until_it_is_back(connection):
    scrape_search(connection, ["1"], [detail_response("1")])
    scrape_search(connection, [], [detail_response("1", status="R")], days=1)

    still_reserved, fetched_ids = scrape_search(connection, [], [detail_response("1", status="R")], days=2)
    assert (fetched_ids, still_reserved.events) == (["1"], [])

    back, fetched_ids = scrape_search(connection, ["1"], [detail_response("1")], days=3)
    assert (fetched_ids, back.rechecked_ids) == (["1"], [])
    assert change_values(back) == [("1", ChangeKind.STATUS_CHANGED, "reserved", "open")]


def test_a_changed_card_makes_a_fresh_listing_be_fetched(connection):
    scrape_search(connection, ["1"], [detail_response("1", price="8000.00")], card_price="S$8,000")

    scrape, fetched_ids = scrape_search(
        connection, ["1"], [detail_response("1", price="7500.00")], days=1, card_price="S$7,500"
    )

    assert fetched_ids == ["1"]
    assert change_values(scrape) == [("1", ChangeKind.PRICE_CHANGED, "8000.0", "7500.0")]


def test_a_price_change_whose_page_fetch_never_happened_is_caught_by_the_next_run(connection):
    scrape_search(connection, ["1"], [detail_response("1", price="8000.00")], card_price="S$8,000")
    stopped = FakeCarousell(api_responses=[count_response(1), walk_response(["1"], "S$7,500"), *blocked_responses()])
    with pytest.raises(CarousellBlockedError):
        scrape_category(stopped.client(), connection, CATEGORY_ID, timedelta(days=7), clock)

    scrape, fetched_ids = scrape_search(
        connection, ["1"], [detail_response("1", price="7500.00")], days=1, card_price="S$7,500"
    )

    assert scrape.bands[0].card_changed_ids == []  # the stopped run already stored the new card
    assert fetched_ids == ["1"]
    assert change_values(scrape) == [("1", ChangeKind.PRICE_CHANGED, "8000.0", "7500.0")]


def test_a_listing_with_another_category_has_moved_only_once_it_is_out_of_the_search(connection):
    other_category = "5707"
    first = FakeCarousell(api_responses=[count_response(1), walk_response(["1"]), detail_response("1")])
    in_search = scrape_category(first.client(), connection, other_category, ONE_DAY, clock)
    assert change_values(in_search) == [("1", ChangeKind.NEW, None, "open")]

    second = FakeCarousell(api_responses=[count_response(0), detail_response("1")])
    out_of_search = scrape_category(second.client(), connection, other_category, ONE_DAY, clock)
    assert change_values(out_of_search) == [("1", ChangeKind.STATUS_CHANGED, "open", "moved")]


def test_an_edited_description_is_found_when_the_detail_has_aged(connection):
    scrape_search(connection, ["1"], [detail_response("1")])
    edited = detail_response("1", description="Another description")

    scrape, _ = scrape_search(connection, ["1"], [edited], days=8)

    assert change_values(scrape) == [("1", ChangeKind.EDITED, None, None)]
    [(_, latest_detail)] = storage.load_watched_listing_details(connection, CATEGORY_ID)
    assert latest_detail.description == "Another description"


def test_a_failed_detail_leaves_the_watched_row_untouched(connection):
    scrape_search(connection, ["1"], [detail_response("1")])
    before = watched_listing(connection, "1")

    scrape, _ = scrape_search(connection, [], [not_found()], days=1)

    assert (scrape.details.failed_ids, scrape.events) == (["1"], [])
    assert watched_listing(connection, "1") == before


def test_a_checked_listing_without_a_stored_detail_is_skipped(connection):
    assert record_listing_changes(connection, CATEGORY_ID, {}, ["1"], [], ["1"], clock) == []

    assert storage.load_watched_listings(connection, CATEGORY_ID) == {}
