"""Tests for storage's category watch tables (temporary SQLite database)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from carousearch import storage
from carousearch.carousell.parse import parse_listing_detail_response
from carousearch.filters.schema import ListingDetail
from carousearch.market.listing_watch import (
    ChangeKind,
    ListingEvent,
    ListingStatus,
    WatchedListing,
    observe_listing,
)

from fixture_files import load_json_fixture

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LATER = NOON + timedelta(days=1)
CATEGORY_ID = "1234"
OTHER_CATEGORY_ID = "5707"
WATCHED = WatchedListing(
    category_id=CATEGORY_ID,
    listing_id="100",
    status=ListingStatus.RESERVED,
    price=8000.0,
    content_hash="0123456789abcdef",
    first_seen_at=NOON,
    last_checked_at=LATER,
)
NEW_EVENT = ListingEvent(CATEGORY_ID, "100", NOON, ChangeKind.NEW, None, "open")


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "carousearch.db")
    yield database
    database.close()


def listing_detail(listing_id: str, **changes: Any) -> ListingDetail:
    detail = parse_listing_detail_response(load_json_fixture("listing_detail.json"))
    return detail.model_copy(update={"id": listing_id, "category_id": CATEGORY_ID} | changes)


# --- watched_listings ----------------------------------------------------------


def test_save_then_load_a_watched_listing(connection) -> None:
    storage.save_watched_listing(connection, WATCHED)

    loaded = storage.load_watched_listings(connection, CATEGORY_ID)

    assert loaded == {"100": WATCHED}
    assert loaded["100"].first_seen_at.tzinfo is not None
    assert loaded["100"].last_checked_at.tzinfo is not None


def test_a_second_save_replaces_the_row(connection) -> None:
    sold = replace(WATCHED, status=ListingStatus.SOLD, price=None)
    storage.save_watched_listing(connection, WATCHED)
    storage.save_watched_listing(connection, sold)

    assert storage.load_watched_listings(connection, CATEGORY_ID) == {"100": sold}


def test_another_categorys_listings_are_not_loaded(connection) -> None:
    storage.save_watched_listing(connection, replace(WATCHED, category_id=OTHER_CATEGORY_ID))

    assert storage.load_watched_listings(connection, CATEGORY_ID) == {}


# --- listing_versions -------------------------------------------------------------


def test_versions_accumulate_with_what_was_observed(connection) -> None:
    first = listing_detail("100", price=8000.0)
    second = listing_detail("100", price=7500.0, title="Second title")
    observations = [observe_listing(CATEGORY_ID, detail, in_search=True) for detail in [first, second]]
    storage.add_listing_version(connection, observations[0], first, NOON)
    storage.add_listing_version(connection, observations[1], second, LATER)

    rows = connection.execute(
        "SELECT listing_id, captured_at, status, price, content_hash, detail_json FROM listing_versions ORDER BY id"
    ).fetchall()

    assert [row[:5] for row in rows] == [
        ("100", storage.to_text(NOON), "open", 8000.0, observations[0].content_hash),
        ("100", storage.to_text(LATER), "open", 7500.0, observations[1].content_hash),
    ]
    assert [ListingDetail.model_validate_json(row[5]) for row in rows] == [first, second]


# --- load_watched_listing_details ---------------------------------------------------


def test_a_watched_listing_has_its_latest_fetched_page_although_no_version_was_stored(connection) -> None:
    first = listing_detail("100", like_count=1)
    fetched_again = listing_detail("100", like_count=40)
    storage.save_watched_listing(connection, WATCHED)
    storage.add_listing_version(connection, observe_listing(CATEGORY_ID, first, in_search=True), first, NOON)
    storage.cache_listing_detail(connection, first, NOON)
    storage.cache_listing_detail(connection, fetched_again, LATER)

    assert storage.load_watched_listing_details(connection, CATEGORY_ID) == [(WATCHED, fetched_again)]


def test_a_watched_listing_without_a_cached_page_is_left_out(connection) -> None:
    storage.save_watched_listing(connection, WATCHED)

    assert storage.load_watched_listing_details(connection, CATEGORY_ID) == []


def test_watched_details_are_ordered_by_price_then_id_with_no_price_last(connection) -> None:
    for listing_id, price in [("1", None), ("2", 900.0), ("4", 100.0), ("3", 100.0)]:
        storage.save_watched_listing(connection, replace(WATCHED, listing_id=listing_id, price=price))
        storage.cache_listing_detail(connection, listing_detail(listing_id), NOON)

    loaded = storage.load_watched_listing_details(connection, CATEGORY_ID)

    assert [watched.listing_id for watched, _ in loaded] == ["3", "4", "2", "1"]
    assert [detail.id for _, detail in loaded] == ["3", "4", "2", "1"]


# --- listing_events ------------------------------------------------------------------


def test_events_are_loaded_as_they_were_added(connection) -> None:
    events = [
        NEW_EVENT,
        replace(NEW_EVENT, kind=ChangeKind.PRICE_CHANGED, old_value="8000.0", new_value=None),
        replace(NEW_EVENT, kind=ChangeKind.EDITED, old_value=None, new_value=None),
    ]
    storage.add_listing_events(connection, events)

    assert storage.load_latest_listing_events(connection, CATEGORY_ID) == events


def test_only_the_newest_runs_events_of_the_category_are_loaded(connection) -> None:
    newest = replace(NEW_EVENT, detected_at=LATER, kind=ChangeKind.EDITED, new_value=None)
    other_category = replace(NEW_EVENT, category_id=OTHER_CATEGORY_ID, detected_at=LATER + timedelta(days=1))
    storage.add_listing_events(connection, [NEW_EVENT, newest, other_category])

    assert storage.load_latest_listing_events(connection, CATEGORY_ID) == [newest]


def test_a_category_without_events(connection) -> None:
    assert storage.load_latest_listing_events(connection, CATEGORY_ID) == []
