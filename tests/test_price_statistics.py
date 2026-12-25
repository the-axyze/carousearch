"""Unit tests for market.price_statistics: the groups of every level, their statistics, the CSV rows and the file."""

import csv
from pathlib import Path

import pytest
from test_price_ranges import (
    EXPIRY,
    ITEM,
    NOW,
    ONE_FIELD_SPEC,
    THREE_FIELD_SPEC,
    TWO_FIELD_SPEC,
    VARIANT,
    tracked,
    unread,
)

from carousearch.market.analysis import PriceStats, price_stats
from carousearch.market.price_ranges import price_range_report
from carousearch.market.price_statistics import (
    STATISTIC_COLUMNS,
    GroupStatistics,
    group_statistics,
    statistics_group_value,
    statistics_rows,
    write_statistics_csv,
)
from carousearch.market.tracker_spec import TrackerSpec

THREE_LEVELS = [
    GroupStatistics(("X",), price_stats([100.0, 200.0, 300.4, 400.0, 500.0])),
    GroupStatistics(("X", "A"), price_stats([100.4, 200.0, 300.0, 400.0])),
    GroupStatistics(("X", "A", "2031"), price_stats([100.0])),
]


def group_counts(spec: TrackerSpec, items: list) -> list[tuple[tuple[str, ...], int]]:
    return [(group.group_values, group.stats.count) for group in group_statistics(spec, items)]


# --- statistics_group_value ---------------------------------------------------------


def test_a_date_groups_by_year_and_other_fields_as_on_the_pages() -> None:
    assert statistics_group_value(EXPIRY, "2031-04-15") == "2031"
    assert statistics_group_value(EXPIRY, None) == "unknown"
    assert statistics_group_value(VARIANT, "A") == "A"
    assert statistics_group_value(ITEM, " a  b ") == "A B"


# --- group_statistics -----------------------------------------------------------------


def test_one_group_field_gives_one_level() -> None:
    items = [tracked("1", 100.0, variant="A"), tracked("2", 200.0, variant="B"), tracked("3", 300.0, variant="B")]

    assert group_counts(ONE_FIELD_SPEC, items) == [(("B",), 2), (("A",), 1)]


def test_two_group_fields_give_two_levels() -> None:
    items = [tracked("1", 100.0, expiry="2029-01-15"), tracked("2", 200.0, expiry="2030-01-15")]

    assert group_counts(TWO_FIELD_SPEC, items) == [(("A",), 2), (("A", "2029"), 1), (("A", "2030"), 1)]


def test_three_group_fields_give_three_levels() -> None:
    items = [
        tracked("1", 100.0, item="x", variant="A", expiry="2029-01-15"),
        tracked("2", 200.0, item="x", variant="B", expiry="2029-01-15"),
        tracked("3", 300.0, item="x", variant="B", expiry="2029-06-15"),
    ]

    assert group_counts(THREE_FIELD_SPEC, items) == [
        (("X",), 3),
        (("X", "B"), 2),
        (("X", "A"), 1),
        (("X", "B", "2029"), 2),
        (("X", "A", "2029"), 1),
    ]


def test_a_year_here_is_two_months_on_the_pages() -> None:
    items = [tracked("1", 100.0, expiry="2029-01-15"), tracked("2", 200.0, expiry="2029-06-15")]

    report = price_range_report(TWO_FIELD_SPEC, items, NOW)

    assert group_counts(TWO_FIELD_SPEC, items) == [(("A",), 2), (("A", "2029"), 2)]
    assert [price_range.key for price_range in report.sections[0].ranges] == ["2029-01", "2029-06"]


def test_a_text_field_groups_without_regard_to_case_or_spacing() -> None:
    items = [tracked("1", 100.0, item="v3  long"), tracked("2", 200.0, item=" V3 Long ")]

    assert group_counts(THREE_FIELD_SPEC, items)[0] == (("V3 LONG",), 2)


def test_only_read_kept_priced_listings_count_and_each_once() -> None:
    items = [
        tracked("1", 100.0),
        tracked("1", 100.0),
        tracked("2", 200.0, kind="part"),
        tracked("3", 300.0, kind=None),
        tracked("4", None),
        tracked("5", 0.0),
        unread("6"),
    ]

    assert group_counts(ONE_FIELD_SPEC, items) == [(("A",), 1)]


def test_a_null_value_is_unknown() -> None:
    items = [tracked("1", 100.0, variant=None, expiry=None)]

    assert group_counts(TWO_FIELD_SPEC, items) == [(("unknown",), 1), (("unknown", "unknown"), 1)]


def test_groups_of_the_same_count_are_ordered_by_their_values() -> None:
    items = [tracked("1", 100.0, item="z"), tracked("2", 200.0, item="x"), tracked("3", 300.0, item="y")]

    assert [values for values, _ in group_counts(THREE_FIELD_SPEC, items)[:3]] == [("X",), ("Y",), ("Z",)]


def test_the_statistics_of_a_known_set_of_prices() -> None:
    items = [tracked(str(price), price) for price in [500.0, 100.0, 300.0, 200.0, 900.0]]

    assert group_statistics(ONE_FIELD_SPEC, items) == [
        GroupStatistics(
            ("A",),
            PriceStats(count=5, minimum=100.0, p25=200.0, median=300.0, p75=500.0, maximum=900.0, mean=400.0),
        )
    ]


def test_no_listings_give_no_statistics() -> None:
    assert group_statistics(TWO_FIELD_SPEC, []) == []


# --- statistics_rows --------------------------------------------------------------------


def test_the_columns_are_in_order() -> None:
    rows = statistics_rows(THREE_FIELD_SPEC, NOW, THREE_LEVELS)

    assert all(list(row) == ["computed_at", "item", "variant", "expiry", *STATISTIC_COLUMNS] for row in rows)
    assert rows[0]["computed_at"] == NOW.isoformat()


def test_group_cells_beyond_the_level_are_empty() -> None:
    rows = statistics_rows(THREE_FIELD_SPEC, NOW, THREE_LEVELS)

    assert [(row["item"], row["variant"], row["expiry"]) for row in rows] == [
        ("X", None, None),
        ("X", "A", None),
        ("X", "A", "2031"),
    ]


def test_five_listings_have_every_statistic_in_whole_dollars() -> None:
    row = statistics_rows(THREE_FIELD_SPEC, NOW, THREE_LEVELS)[0]

    assert [row[column] for column in STATISTIC_COLUMNS] == [5, 300, 100, 200, 300, 400, 500]


@pytest.mark.parametrize(("row_index", "expected"), [(1, [4, 100, 400]), (2, [1, 100, 100])])
def test_below_five_listings_only_the_count_lowest_and_highest_are_shown(row_index: int, expected: list[int]) -> None:
    row = statistics_rows(THREE_FIELD_SPEC, NOW, THREE_LEVELS)[row_index]

    assert [row["listing_count"], row["minimum"], row["maximum"]] == expected
    assert [row[column] for column in ("mean", "p25", "median", "p75")] == [None] * 4


# --- write_statistics_csv -----------------------------------------------------------------


def test_the_file_reads_back_and_starts_with_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "statistics" / "test-tracker.csv"

    write_statistics_csv(path, THREE_FIELD_SPEC, NOW, THREE_LEVELS)

    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [(row["item"], row["variant"], row["listing_count"], row["median"]) for row in rows] == [
        ("X", "", "5", "300"),
        ("X", "A", "4", ""),
        ("X", "A", "1", ""),
    ]


def test_a_file_without_statistics_has_only_the_header(tmp_path: Path) -> None:
    path = tmp_path / "test-tracker.csv"

    write_statistics_csv(path, ONE_FIELD_SPEC, NOW, [])

    assert path.read_text(encoding="utf-8-sig").splitlines() == [",".join(["computed_at", "variant", *STATISTIC_COLUMNS])]
