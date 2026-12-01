"""Unit tests for market.price_ranges (pure): counts, grouping, month keys, months_until, one group's report and
the excluded listings."""

from datetime import UTC, datetime, timedelta
from typing import Any

from carousearch.agent.extraction import FieldSpec
from carousearch.market.price_ranges import (
    TrackedListing,
    excluded_listings,
    group_report,
    group_value,
    has_group_index,
    listings_in_group,
    months_until,
    price_range_report,
)
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.storage import ListingRow

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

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
TWO_FIELD_SPEC = TrackerSpec.model_validate(SPEC_VALUES)
ONE_FIELD_SPEC = TrackerSpec.model_validate({**SPEC_VALUES, "group_by": ["variant"]})
ITEM_FIELD_VALUES = {"name": "item", "type": "str", "hint": "The item stated."}
THREE_FIELD_SPEC = TrackerSpec.model_validate(
    {**SPEC_VALUES, "fields": [*SPEC_VALUES["fields"], ITEM_FIELD_VALUES], "group_by": ["item", "variant", "expiry"]}
)
EXPIRY = TWO_FIELD_SPEC.fields[2]
VARIANT = TWO_FIELD_SPEC.fields[1]
ITEM = THREE_FIELD_SPEC.fields[3]


def make_row(listing_id: str, price: float | None) -> ListingRow:
    return ListingRow(
        listing_id=listing_id,
        title=f"Listing {listing_id}",
        price=price,
        currency="SGD",
        price_display="S$?" if price is None else f"S${price:g}",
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


def tracked(
    listing_id: str, price: float | None, kind: str | None = "whole", variant: str | None = "A",
    expiry: str | None = "2029-01-15", item: str | None = None,
) -> TrackedListing:
    facts = {"kind": kind, "variant": variant, "expiry": expiry, "item": item}
    return TrackedListing(make_row(listing_id, price), facts)


def unread(listing_id: str, price: float | None = 100.0) -> TrackedListing:
    return TrackedListing(make_row(listing_id, price), None)


def test_the_counts_add_up() -> None:
    items = [
        tracked("1", 100.0),
        tracked("1", 100.0),  # a duplicate id counts once
        tracked("2", 200.0, kind="part"),
        tracked("3", 300.0, kind=None),
        tracked("4", None),
        unread("5"),
        tracked("6", 150.0),
    ]

    report = price_range_report(TWO_FIELD_SPEC, items, NOW)

    assert report.harvested_count == 6
    assert (report.kept_count, report.excluded_count, report.unread_count, report.unpriced_count) == (2, 2, 1, 1)
    assert report.harvested_count == (
        report.kept_count + report.excluded_count + report.unread_count + report.unpriced_count
    )
    assert report.computed_at == NOW


def test_a_price_of_0_is_not_a_price() -> None:
    items = [tracked("1", 0.0), tracked("2", 100.0), tracked("3", 0.0, kind="part")]

    report = price_range_report(TWO_FIELD_SPEC, items, NOW)

    assert (report.kept_count, report.excluded_count, report.unread_count, report.unpriced_count) == (1, 1, 0, 1)
    assert report.harvested_count == (
        report.kept_count + report.excluded_count + report.unread_count + report.unpriced_count
    )
    assert [row.listing_id for section in report.sections for row in section.listings] == ["2"]


def test_a_null_value_does_not_match_the_keep_rule() -> None:
    report = price_range_report(TWO_FIELD_SPEC, [tracked("1", 100.0, kind=None)], NOW)

    assert report.excluded_count == 1
    assert report.sections == []


def test_without_a_keep_rule_every_read_listing_is_kept() -> None:
    spec = TrackerSpec.model_validate({**SPEC_VALUES, "keep": None})

    report = price_range_report(spec, [tracked("1", 100.0, kind="part"), tracked("2", 200.0, kind=None)], NOW)

    assert report.kept_count == 2
    assert report.excluded_count == 0


def test_one_field_grouping_has_sections_without_ranges() -> None:
    items = [tracked("1", 300.0, variant="B"), tracked("2", 100.0, variant="A"), tracked("3", 200.0, variant="B")]

    report = price_range_report(ONE_FIELD_SPEC, items, NOW)

    assert [section.key for section in report.sections] == ["A", "B"]
    section_b = report.sections[1]
    assert [row.listing_id for row in section_b.listings] == ["3", "1"]  # price ascending
    assert (section_b.stats.count, section_b.stats.minimum, section_b.stats.maximum) == (2, 200.0, 300.0)
    assert section_b.ranges == []


def test_two_field_grouping_has_month_ranges_inside_sections() -> None:
    items = [
        tracked("1", 300.0, expiry="2029-01-15"),
        tracked("2", 100.0, expiry="2029-01-01"),
        tracked("3", 200.0, expiry="2028-06-30"),
        tracked("4", 250.0, variant="B", expiry=None),
    ]

    report = price_range_report(TWO_FIELD_SPEC, items, NOW)

    section_a, section_b = report.sections
    assert section_a.stats.count == 3
    assert [(price_range.key, price_range.stats.count) for price_range in section_a.ranges] == [
        ("2028-06", 1),
        ("2029-01", 2),
    ]
    assert [row.listing_id for row in section_a.ranges[1].listings] == ["2", "1"]
    assert [price_range.key for price_range in section_b.ranges] == ["unknown"]


def test_unknown_sorts_last() -> None:
    items = [tracked("1", 100.0, variant=None), tracked("2", 200.0, variant="B"), tracked("3", 300.0, variant="A")]

    report = price_range_report(ONE_FIELD_SPEC, items, NOW)

    assert [section.key for section in report.sections] == ["A", "B", "unknown"]


def test_group_value() -> None:
    assert group_value(EXPIRY, "2029-01-15") == "2029-01"
    assert group_value(EXPIRY, None) == "unknown"
    assert group_value(VARIANT, "A") == "A"
    count = FieldSpec(name="count", type="int", hint="How many.")
    assert group_value(count, 2) == "2"


def test_months_until_across_a_year_end() -> None:
    assert months_until("2027-02", NOW) == 2
    assert months_until("2026-12", NOW) == 0


def test_months_until_a_past_month_is_negative() -> None:
    assert months_until("2026-09", NOW) == -3


def test_months_until_uses_singapore_time() -> None:
    late_evening_utc = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)  # already 1 December in Singapore

    assert months_until("2027-01", late_evening_utc) == 1


def test_months_until_of_a_key_that_is_not_a_month() -> None:
    assert months_until("unknown", NOW) is None
    assert months_until("A", NOW) is None


def test_group_value_of_a_text_field_ignores_case_and_spacing() -> None:
    assert group_value(ITEM, " v3 ") == "V3"
    assert group_value(ITEM, "a  b") == "A B"
    assert group_value(ITEM, "") == "unknown"
    assert group_value(ITEM, None) == "unknown"


def test_has_group_index() -> None:
    assert has_group_index(THREE_FIELD_SPEC)
    assert not has_group_index(TWO_FIELD_SPEC)
    assert not has_group_index(ONE_FIELD_SPEC)


def test_listings_in_group() -> None:
    items = [
        tracked("1", 100.0, item="v3"),
        tracked("2", 200.0, item=" V3 "),
        tracked("3", 300.0, item="other"),
        tracked("4", 400.0, item=None),
        unread("5"),
    ]

    assert [item.row.listing_id for item in listings_in_group(THREE_FIELD_SPEC, items, "V3")] == ["1", "2"]
    assert [item.row.listing_id for item in listings_in_group(THREE_FIELD_SPEC, items, "unknown")] == ["4"]


def test_group_report_groups_one_group_by_the_other_two_fields() -> None:
    items = [
        tracked("1", 300.0, variant="A", expiry="2029-01-15", item="v3"),
        tracked("2", 100.0, variant="A", expiry="2029-06-01", item="V3"),
        tracked("3", 200.0, variant="B", expiry="2030-01-01", item="v3"),
        tracked("4", 250.0, kind="part", item="v3"),
        tracked("5", 900.0, item="other"),
        unread("6"),
    ]

    report = group_report(THREE_FIELD_SPEC, items, "V3", NOW)

    assert report.spec.group_by == ["variant", "expiry"]
    assert [section.key for section in report.sections] == ["A", "B"]
    assert [price_range.key for price_range in report.sections[0].ranges] == ["2029-01", "2029-06"]
    assert (report.harvested_count, report.kept_count, report.excluded_count, report.unread_count) == (4, 3, 1, 0)
    assert THREE_FIELD_SPEC.group_by == ["item", "variant", "expiry"]  # the tracker's own spec is unchanged


def test_excluded_listings_are_the_read_listings_the_keep_rule_set_aside() -> None:
    items = [
        tracked("1", 100.0),
        tracked("2", 300.0, kind="part"),
        tracked("3", None, kind="part"),
        tracked("4", 200.0, kind="part"),
        tracked("4", 200.0, kind="part"),  # a duplicate id once
        tracked("5", 50.0, kind=None),
        unread("6"),
    ]

    excluded = excluded_listings(TWO_FIELD_SPEC, items)

    assert [item.row.listing_id for item in excluded] == ["4", "2", "3", "5"]  # by value, "unknown" last; by price


def test_without_a_keep_rule_nothing_is_excluded() -> None:
    spec = TrackerSpec.model_validate({**SPEC_VALUES, "keep": None})

    assert excluded_listings(spec, [tracked("1", 100.0, kind="part")]) == []
