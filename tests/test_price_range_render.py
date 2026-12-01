"""Unit tests for market.price_range_render (pure): the text report, the JSON report and the refresh line."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from carousearch.market.price_range_render import (
    describe_tracker_refresh,
    render_price_ranges_json,
    render_price_ranges_text,
)
from carousearch.market.price_ranges import TrackedListing, price_range_report
from carousearch.market.tracker import TrackerRefresh
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.storage import ListingRow

NOW = datetime(2026, 12, 1, 2, 5, tzinfo=UTC)  # 10:05 in Singapore

SPEC_VALUES: dict[str, Any] = {
    "name": "test-tracker",
    "title": "Test tracker",
    "searches": [{"query": "test item"}],
    "fields": [
        {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers."},
        {"name": "variant", "type": "enum", "enum_values": ["A", "B"], "hint": "The variant stated."},
        {"name": "expiry", "type": "date", "hint": "The expiry date stated."},
    ],
    "keep": {"field": "kind", "values": ["whole"]},
    "group_by": ["variant", "expiry"],
}
SPEC = TrackerSpec.model_validate(SPEC_VALUES)


def tracked(listing_id: str, price: float, variant: str, expiry: str | None, kind: str = "whole") -> TrackedListing:
    row = ListingRow(
        listing_id=listing_id,
        title=f"Listing {listing_id}",
        price=price,
        currency="SGD",
        price_display=f"S${price:g}",
        condition=None,
        condition_label=None,
        like_count=0,
        seller_username=None,
        seller_id=None,
        thumbnail_url=None,
        listing_url=f"https://www.carousell.sg/p/{listing_id}/",
        posted_or_bumped_at=None,
        posted_or_bumped_kind=None,
        content_hash="hash",
        first_seen_at=NOW - timedelta(days=1),
        last_seen_at=NOW,
        last_changed_at=NOW,
    )
    return TrackedListing(row, {"kind": kind, "variant": variant, "expiry": expiry})


def sample_report():
    return price_range_report(
        SPEC,
        [
            tracked("1", 4000.0, "A", "2029-01-15"),
            tracked("2", 4500.5, "A", "2029-01-20"),
            tracked("3", 3000.0, "A", None),
            tracked("4", 5200.0, "B", "2030-06-01"),
            tracked("5", 900.0, "A", None, kind="part"),
        ],
        NOW,
    )


def test_text_report_has_a_heading_counts_sections_and_ranges() -> None:
    text = render_price_ranges_text(sample_report())

    assert text.splitlines()[:2] == [
        "Test tracker",
        "4 of 5 listings (1 excluded, 0 not read yet, 0 without a price); computed 2026-12-01 10:05 SGT",
    ]
    assert "A  n=3  low S$3,000  median S$4,000  high S$4,500" in text
    assert "  2029-01 (25 mo)  n=2  low S$4,000  median S$4,250  high S$4,500" in text
    assert "  unknown  n=1  low S$3,000  median S$3,000  high S$3,000" in text
    assert "B  n=1  low S$5,200" in text
    assert "  2030-06 (42 mo)  n=1" in text


def test_text_report_without_priced_listings_says_so() -> None:
    report = price_range_report(SPEC, [], NOW)

    assert "No priced listings to show yet." in render_price_ranges_text(report)


def test_json_report_parses_and_lists_each_range_listings() -> None:
    payload = json.loads(render_price_ranges_json(sample_report()))

    assert payload["name"] == "test-tracker"
    assert (payload["kept_count"], payload["excluded_count"], payload["harvested_count"]) == (4, 1, 5)
    section_a = payload["sections"][0]
    assert section_a["key"] == "A"
    assert section_a["stats"]["count"] == 3
    first_range = section_a["ranges"][0]
    assert (first_range["key"], first_range["months_until"]) == ("2029-01", 25)
    assert first_range["listings"][0] == {
        "listing_id": "1",
        "title": "Listing 1",
        "price": 4000.0,
        "listing_url": "https://www.carousell.sg/p/1/",
    }
    assert section_a["ranges"][1]["months_until"] is None  # "unknown"


def test_describe_tracker_refresh_is_one_line() -> None:
    refresh = TrackerRefresh(
        run_ids=[1],
        listing_ids=["1", "2", "3"],
        details_fetched=8,
        facts_saved=7,
        failed_listing_ids=["9"],
        waiting_listing_ids=["10", "11"],
    )

    assert describe_tracker_refresh(refresh) == "8 pages read, 7 facts saved, 1 failed, 2 waiting"
