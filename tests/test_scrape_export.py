import codecs
import csv
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from carousearch.carousell.parse import parse_listing_detail_response
from carousearch.filters.schema import ListingDetail
from carousearch.market.listing_watch import ChangeKind, ListingEvent, ListingStatus, WatchedListing
from carousearch.market.scrape_export import (
    CHANGE_COLUMNS,
    FIXED_COLUMNS,
    display_columns,
    export_row,
    leading_integer,
    write_changes_csv,
    write_listings_csv,
)

from fixture_files import load_json_fixture

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def listing_detail(**changes: Any) -> ListingDetail:
    return parse_listing_detail_response(load_json_fixture("listing_detail.json")).model_copy(update=changes)


def watched(detail: ListingDetail, status: ListingStatus = ListingStatus.OPEN) -> tuple[WatchedListing, ListingDetail]:
    return WatchedListing("1234", detail.id, status, detail.price, "hash-a", NOW, NOW), detail


def change(listing_id: str, kind: ChangeKind, old_value: str | None, new_value: str | None) -> ListingEvent:
    return ListingEvent("1234", listing_id, NOW, kind, old_value, new_value)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("13 people also want this!", 13), ("2 people also want this!", 2), ("1,200 people also want this!", 1200),
        ("people", None), (None, None), ("", None),
    ],
)
def test_leading_integer(text: str | None, expected: int | None) -> None:
    assert leading_integer(text) == expected


def test_a_row_holds_the_fixed_columns_in_order() -> None:
    assert tuple(export_row(listing_detail(), ListingStatus.OPEN)) == FIXED_COLUMNS


def test_a_row_takes_its_values_from_the_model() -> None:
    detail = listing_detail(display_fields={"popular_listing_nudge": "13 people also want this!"})

    row = export_row(detail, ListingStatus.OPEN)

    assert row["listing_id"] == detail.id
    assert row["listing_url"] == detail.listing_url
    assert row["title"] == detail.title
    assert (row["price"], row["currency"], row["price_display"]) == (detail.price, "SGD", detail.price_display)
    assert row["like_count"] == detail.like_count
    assert row["people_want_this"] == 13
    assert row["condition"] == detail.condition_label
    assert (row["category_id"], row["category_name"]) == (detail.category_id, detail.category_name)
    assert row["description"] == detail.description
    assert row["created_at"] == "2026-10-23T17:03:23+00:00"
    assert row["last_modified_at"] == "2026-10-23T17:08:30+00:00"
    assert (row["meetup_available"], row["mailing_available"]) == (True, False)
    assert (row["seller_username"], row["seller_id"]) == (detail.seller_username, detail.seller_id)
    assert row["seller_joined_at"] == "2019-05-11T01:16:31+00:00"
    assert (row["seller_rating"], row["seller_review_count"]) == (detail.seller_rating, detail.seller_review_count)
    assert row["seller_response_rate"] == "H"
    assert (row["seller_mobile_verified"], row["seller_id_verified"]) == (True, True)


def test_a_row_takes_the_rest_from_the_raw_listing() -> None:
    raw = {
        "original_price_formatted": "1,200",
        "status": "L",
        "status_updated": "2026-12-03T07:46:44Z",
        "expiry_date": "2027-01-21T17:03:23Z",
        "flags": {"seller_type": "type_a"},
        "seller": {
            "positive_reviews_count": 87, "neutral_reviews_count": 2, "negative_reviews_count": 1,
            "followers_count": 17,
        },
    }

    row = export_row(listing_detail(raw=raw), ListingStatus.SOLD)

    assert row["original_price"] == "1,200"
    assert row["status"] == "sold"  # the watch's word, not the stored page's code
    assert row["status_updated_at"] == "2026-12-03T07:46:44Z"
    assert row["expires_at"] == "2027-01-21T17:03:23Z"
    assert row["seller_type"] == "type_a"
    assert row["seller_positive_reviews"] == 87
    assert row["seller_neutral_reviews"] == 2
    assert row["seller_negative_reviews"] == 1
    assert row["seller_followers"] == 17


def test_what_a_listing_lacks_is_an_empty_cell(tmp_path: Path) -> None:
    path = tmp_path / "listings.csv"
    bare = listing_detail(
        raw={}, seller_verification=None, created_at=None, last_modified_at=None, seller_joined_at=None
    )

    write_listings_csv(path, [watched(bare)])

    [row] = read_csv(path)
    empty_columns = [
        "original_price", "people_want_this", "status_updated_at", "created_at", "last_modified_at", "expires_at", "seller_type",
        "seller_joined_at", "seller_positive_reviews", "seller_neutral_reviews", "seller_negative_reviews",
        "seller_followers", "seller_mobile_verified", "seller_id_verified",
    ]
    assert {name: row[name] for name in empty_columns} == dict.fromkeys(empty_columns, "")


def test_photo_urls_and_meetup_names_are_joined() -> None:
    detail = listing_detail(image_urls=["https://example.com/1.jpg", "https://example.com/2.jpg"])

    row = export_row(detail, ListingStatus.OPEN)

    assert row["photo_count"] == 2
    assert row["photo_urls"] == "https://example.com/1.jpg | https://example.com/2.jpg"
    assert row["meetup_locations"].split(" | ") == [location.name for location in detail.meetup_locations]


def test_display_columns_are_every_listings_fields_without_the_fixed_ones() -> None:
    details = [
        listing_detail(display_fields={"field_b": "Value B", "title": "Title", "likes_count": "37 Likes"}),
        listing_detail(display_fields={"field_a": "Value A", "field_b": "Value C", "time_created": "moments ago"}),
    ]

    assert display_columns(details) == ["field_a", "field_b"]


def test_a_display_field_named_like_a_fixed_column_is_left_out(tmp_path: Path) -> None:
    path = tmp_path / "listings.csv"
    details = [listing_detail(display_fields={"status": "Value S", "field_a": "Value A"})]

    write_listings_csv(path, [watched(detail) for detail in details])

    assert display_columns(details) == ["field_a"]
    with path.open(encoding="utf-8-sig", newline="") as file:
        header = next(csv.reader(file))
    assert len(header) == len(set(header))


def test_the_file_has_a_header_and_one_row_per_listing(tmp_path: Path) -> None:
    path = tmp_path / "scrapes" / "listings.csv"
    description = 'First line, with a comma\nSecond line, with "quotes"'
    details = [
        listing_detail(id="1", description=description, display_fields={"field_b": "Value B"}),
        listing_detail(id="2", display_fields={"field_a": "Value A"}),
    ]

    write_listings_csv(path, [watched(detail) for detail in details])

    assert path.read_bytes().startswith(codecs.BOM_UTF8)
    rows = read_csv(path)
    assert list(rows[0]) == [*FIXED_COLUMNS, "field_a", "field_b"]
    assert [(row["listing_id"], row["field_a"], row["field_b"]) for row in rows] == [
        ("1", "", "Value B"), ("2", "Value A", ""),
    ]
    assert rows[0]["description"] == description


def test_no_listings_give_a_file_with_only_the_header(tmp_path: Path) -> None:
    path = tmp_path / "listings.csv"

    write_listings_csv(path, [])

    assert path.read_text(encoding="utf-8-sig").splitlines() == [",".join(FIXED_COLUMNS)]


# --- write_changes_csv ---------------------------------------------------------------------


def test_the_changes_file_has_one_row_per_event(tmp_path: Path) -> None:
    path = tmp_path / "scrapes" / "changes.csv"
    listings = [
        watched(listing_detail(id="1", title="Title 1", display_fields={"field_a": "Value A"}), ListingStatus.SOLD),
        watched(listing_detail(id="2", title="Title 2", display_fields={"field_b": "Value B"})),
        watched(listing_detail(id="3", title="Unchanged")),
    ]
    events = [
        change("1", ChangeKind.STATUS_CHANGED, "open", "sold"),
        change("1", ChangeKind.PRICE_CHANGED, "8000.0", "7500.0"),
        change("2", ChangeKind.EDITED, None, None),
    ]

    write_changes_csv(path, events, listings)

    assert path.read_bytes().startswith(codecs.BOM_UTF8)
    rows = read_csv(path)
    assert list(rows[0]) == [*CHANGE_COLUMNS, *FIXED_COLUMNS, "field_a", "field_b"]
    assert [tuple(row[name] for name in ["listing_id", *CHANGE_COLUMNS[1:]]) for row in rows] == [
        ("1", "status_changed", "open", "sold"),
        ("1", "price_changed", "8000.0", "7500.0"),
        ("2", "edited", "", ""),
    ]
    assert {row["detected_at"] for row in rows} == {"2026-12-26T12:00:00+00:00"}
    assert [(row["title"], row["status"], row["field_a"], row["field_b"]) for row in rows] == [
        ("Title 1", "sold", "Value A", ""), ("Title 1", "sold", "Value A", ""), ("Title 2", "open", "", "Value B"),
    ]


def test_an_event_of_a_listing_without_a_stored_page_has_only_its_id(tmp_path: Path) -> None:
    path = tmp_path / "changes.csv"

    write_changes_csv(path, [change("9", ChangeKind.NEW, None, "deleted")], [])

    [row] = read_csv(path)
    filled_cells = {name: value for name, value in row.items() if value}
    assert filled_cells == {
        "detected_at": "2026-12-26T12:00:00+00:00", "change": "new", "new_value": "deleted", "listing_id": "9",
    }


def test_no_events_give_a_changes_file_with_only_the_header(tmp_path: Path) -> None:
    path = tmp_path / "changes.csv"

    write_changes_csv(path, [], [])

    assert path.read_text(encoding="utf-8-sig").splitlines() == [",".join([*CHANGE_COLUMNS, *FIXED_COLUMNS])]
