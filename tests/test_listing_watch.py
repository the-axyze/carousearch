from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from carousearch.carousell.parse import parse_listing_detail_response
from carousearch.filters.schema import ListingDetail
from carousearch.market.hashing import listing_page_hash
from carousearch.market.listing_watch import (
    ChangeKind,
    ListingEvent,
    ListingObservation,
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

from fixture_files import load_json_fixture

CATEGORY_ID = "1234"
FIRST_SEEN = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
NOW = FIRST_SEEN + timedelta(days=7)
PREVIOUS = WatchedListing(
    category_id=CATEGORY_ID,
    listing_id="1",
    status=ListingStatus.OPEN,
    price=8000.0,
    content_hash="hash-a",
    first_seen_at=FIRST_SEEN,
    last_checked_at=FIRST_SEEN,
)
UNCHANGED = ListingObservation(listing_id="1", status=ListingStatus.OPEN, price=8000.0, content_hash="hash-a")


def listing_detail(**changes: Any) -> ListingDetail:
    detail = parse_listing_detail_response(load_json_fixture("listing_detail.json"))
    return detail.model_copy(update={"id": "1", "category_id": CATEGORY_ID} | changes)


def event(kind: ChangeKind, old_value: str | None, new_value: str | None) -> ListingEvent:
    return ListingEvent(CATEGORY_ID, "1", NOW, kind, old_value, new_value)


def watched_with_statuses(**status_by_name: ListingStatus) -> dict[str, WatchedListing]:
    return {name: replace(PREVIOUS, listing_id=name, status=status) for name, status in status_by_name.items()}


# --- statuses and observations -----------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("L", ListingStatus.OPEN),
        ("R", ListingStatus.RESERVED),
        ("S", ListingStatus.SOLD),
        ("I", ListingStatus.INACTIVE),
        ("D", ListingStatus.DELETED),
        ("H", ListingStatus.HIDDEN),
        ("Z", ListingStatus.UNKNOWN),
        (None, ListingStatus.UNKNOWN),
    ],
)
def test_status_from_code(code: str | None, status: ListingStatus) -> None:
    assert status_from_code(code) is status


def test_an_open_listing_is_observed_with_its_price_and_page_hash() -> None:
    detail = listing_detail(price=8000.0)

    assert observe_listing(CATEGORY_ID, detail, in_search=True) == ListingObservation(
        listing_id="1", status=ListingStatus.OPEN, price=8000.0, content_hash=listing_page_hash(detail)
    )


def test_a_sold_listing_is_observed_as_sold() -> None:
    assert observe_listing(CATEGORY_ID, listing_detail(raw={"status": "S"}), in_search=False).status is ListingStatus.SOLD


@pytest.mark.parametrize(
    ("own_category_id", "in_search", "status"),
    [
        ("5707", False, ListingStatus.MOVED),
        ("5707", True, ListingStatus.OPEN),  # in the search of a parent category
        (CATEGORY_ID, False, ListingStatus.OPEN),
        (None, False, ListingStatus.OPEN),
    ],
)
def test_only_a_listing_out_of_the_search_and_in_another_category_has_moved(
    own_category_id: str | None, in_search: bool, status: ListingStatus
) -> None:
    detail = listing_detail(category_id=own_category_id)

    assert observe_listing(CATEGORY_ID, detail, in_search).status is status


def test_a_deleted_listing_has_no_page() -> None:
    assert deleted_observation("1") == ListingObservation("1", ListingStatus.DELETED, None, None)


# --- classify_changes ----------------------------------------------------------------------


def test_a_listing_never_seen_before_is_new() -> None:
    assert classify_changes(CATEGORY_ID, None, UNCHANGED, NOW) == [event(ChangeKind.NEW, None, "open")]


def test_a_deleted_listing_never_seen_before_is_new_too() -> None:
    assert classify_changes(CATEGORY_ID, None, deleted_observation("1"), NOW) == [
        event(ChangeKind.NEW, None, "deleted")
    ]


def test_nothing_changed() -> None:
    assert classify_changes(CATEGORY_ID, PREVIOUS, UNCHANGED, NOW) == []


def test_only_the_status_changed() -> None:
    observation = replace(UNCHANGED, status=ListingStatus.SOLD)

    assert classify_changes(CATEGORY_ID, PREVIOUS, observation, NOW) == [
        event(ChangeKind.STATUS_CHANGED, "open", "sold")
    ]


@pytest.mark.parametrize(
    ("old_price", "new_price", "old_value", "new_value"),
    [(8000.0, 7500.0, "8000.0", "7500.0"), (8000.0, None, "8000.0", None), (None, 7500.0, None, "7500.0")],
)
def test_only_the_price_changed(
    old_price: float | None, new_price: float | None, old_value: str | None, new_value: str | None
) -> None:
    previous = replace(PREVIOUS, price=old_price)

    assert classify_changes(CATEGORY_ID, previous, replace(UNCHANGED, price=new_price), NOW) == [
        event(ChangeKind.PRICE_CHANGED, old_value, new_value)
    ]


def test_only_the_page_was_edited() -> None:
    assert classify_changes(CATEGORY_ID, PREVIOUS, replace(UNCHANGED, content_hash="hash-b"), NOW) == [
        event(ChangeKind.EDITED, None, None)
    ]


def test_all_three_changes_come_in_a_fixed_order() -> None:
    observation = ListingObservation("1", ListingStatus.RESERVED, 7500.0, "hash-b")

    assert classify_changes(CATEGORY_ID, PREVIOUS, observation, NOW) == [
        event(ChangeKind.STATUS_CHANGED, "open", "reserved"),
        event(ChangeKind.PRICE_CHANGED, "8000.0", "7500.0"),
        event(ChangeKind.EDITED, None, None),
    ]


def test_a_deleted_listing_changes_only_its_status() -> None:
    assert classify_changes(CATEGORY_ID, PREVIOUS, deleted_observation("1"), NOW) == [
        event(ChangeKind.STATUS_CHANGED, "open", "deleted")
    ]


# --- next_watched_listing --------------------------------------------------------------------


def test_the_row_of_a_new_listing() -> None:
    assert next_watched_listing(CATEGORY_ID, None, UNCHANGED, NOW) == replace(
        PREVIOUS, first_seen_at=NOW, last_checked_at=NOW
    )


def test_the_row_of_a_changed_listing_keeps_when_it_was_first_seen() -> None:
    observation = ListingObservation("1", ListingStatus.RESERVED, None, "hash-b")

    assert next_watched_listing(CATEGORY_ID, PREVIOUS, observation, NOW) == replace(
        PREVIOUS, status=ListingStatus.RESERVED, price=None, content_hash="hash-b", last_checked_at=NOW
    )


def test_the_row_of_a_deleted_listing_keeps_its_last_price_and_hash() -> None:
    assert next_watched_listing(CATEGORY_ID, PREVIOUS, deleted_observation("1"), NOW) == replace(
        PREVIOUS, status=ListingStatus.DELETED, last_checked_at=NOW
    )


def test_the_row_of_a_deleted_listing_never_seen_before() -> None:
    row = next_watched_listing(CATEGORY_ID, None, deleted_observation("1"), NOW)

    assert (row.status, row.price, row.content_hash) == (ListingStatus.DELETED, None, "")
    assert row.first_seen_at == NOW


# --- which listings to fetch -------------------------------------------------------------------


def test_only_open_and_reserved_listings_out_of_the_search_are_rechecked() -> None:
    watched = watched_with_statuses(
        reserved_out=ListingStatus.RESERVED,
        open_out=ListingStatus.OPEN,
        open_in_search=ListingStatus.OPEN,
        sold_out=ListingStatus.SOLD,
        deleted_out=ListingStatus.DELETED,
        inactive_out=ListingStatus.INACTIVE,
        moved_out=ListingStatus.MOVED,
    )

    assert ids_to_recheck(watched, ["open_in_search", "never_seen"]) == ["open_out", "reserved_out"]


def test_what_is_fetched_whatever_its_age() -> None:
    watched = watched_with_statuses(
        open_in_search=ListingStatus.OPEN,
        card_changed=ListingStatus.OPEN,
        back_in_search=ListingStatus.RESERVED,
        open_out=ListingStatus.OPEN,
        sold_out=ListingStatus.SOLD,
    )
    ids_in_search = ["open_in_search", "card_changed", "back_in_search", "never_seen"]

    assert ids_to_fetch_again(watched, ids_in_search, ["card_changed"]) == {
        "card_changed", "back_in_search", "open_out",
    }


def test_watched_listings_whose_card_shows_another_price() -> None:
    watched = watched_with_statuses(
        same_price=ListingStatus.OPEN,
        other_price=ListingStatus.OPEN,
        no_card_price=ListingStatus.OPEN,
        without_a_card=ListingStatus.OPEN,
    )
    card_prices = {"same_price": 8000.0, "other_price": 7500.0, "no_card_price": None, "not_watched": 7500.0}

    assert ids_with_another_price(watched, card_prices) == ["no_card_price", "other_price"]
