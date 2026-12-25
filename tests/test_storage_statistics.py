"""Tests for storage's latest version times and its price_statistics table (temporary SQLite database)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from carousearch import storage
from carousearch.carousell.parse import parse_listing_detail_response
from carousearch.market.analysis import price_stats
from carousearch.market.listing_watch import observe_listing
from carousearch.market.price_statistics import GroupStatistics

from fixture_files import load_json_fixture

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LATER = NOON + timedelta(days=1)
CATEGORY_ID = "1234"
TRACKER_NAME = "test-tracker"
STATISTICS = [
    GroupStatistics(("X",), price_stats([100.0, 200.0, 400.0])),
    GroupStatistics(("X", "A"), price_stats([100.0, 200.0])),
    GroupStatistics(("X", "A", "2031"), price_stats([100.0])),
]


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "carousearch.db")
    yield database
    database.close()


def add_version(connection, listing_id: str, captured_at: datetime) -> None:
    detail = parse_listing_detail_response(load_json_fixture("listing_detail.json"))
    detail = detail.model_copy(update={"id": listing_id})
    storage.add_listing_version(connection, observe_listing(CATEGORY_ID, detail, in_search=True), detail, captured_at)


# --- load_latest_version_times ---------------------------------------------------


def test_the_latest_version_time_of_each_listing(connection) -> None:
    add_version(connection, "one", NOON)
    add_version(connection, "several", LATER)
    add_version(connection, "several", NOON)
    add_version(connection, "not-asked-for", NOON)

    times = storage.load_latest_version_times(connection, ["one", "several", "none"])

    assert times == {"one": NOON, "several": LATER}


def test_version_times_of_more_listings_than_one_query_takes(connection) -> None:
    add_version(connection, "0", NOON)
    add_version(connection, "1200", LATER)

    times = storage.load_latest_version_times(connection, [str(number) for number in range(1201)])

    assert times == {"0": NOON, "1200": LATER}


# --- price_statistics ------------------------------------------------------------


def test_statistics_of_every_level_load_back_in_the_order_saved(connection) -> None:
    storage.save_price_statistics(connection, TRACKER_NAME, NOON, STATISTICS)

    assert storage.load_latest_price_statistics(connection, TRACKER_NAME) == (NOON, STATISTICS)


def test_the_level_and_the_unused_groups_are_stored(connection) -> None:
    storage.save_price_statistics(connection, TRACKER_NAME, NOON, STATISTICS)

    rows = connection.execute("SELECT level, group_1, group_2, group_3 FROM price_statistics ORDER BY level").fetchall()

    assert rows == [(1, "X", None, None), (2, "X", "A", None), (3, "X", "A", "2031")]


def test_two_refreshes_are_kept_and_the_latest_is_loaded(connection) -> None:
    storage.save_price_statistics(connection, TRACKER_NAME, NOON, STATISTICS)
    storage.save_price_statistics(connection, TRACKER_NAME, LATER, STATISTICS[:1])

    row_count = connection.execute("SELECT COUNT(*) FROM price_statistics").fetchone()[0]

    assert row_count == 4
    assert storage.load_latest_price_statistics(connection, TRACKER_NAME) == (LATER, STATISTICS[:1])


def test_another_trackers_statistics_are_not_loaded(connection) -> None:
    storage.save_price_statistics(connection, TRACKER_NAME, NOON, STATISTICS)
    storage.save_price_statistics(connection, "other-tracker", LATER, STATISTICS[:1])

    assert storage.load_latest_price_statistics(connection, TRACKER_NAME) == (NOON, STATISTICS)


def test_a_tracker_without_statistics(connection) -> None:
    assert storage.load_latest_price_statistics(connection, TRACKER_NAME) is None
