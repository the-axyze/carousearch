"""Price statistics per group of a tracker's listings, kept on every refresh so the market can be followed over time.

The listings counted are those of `price_ranges.price_range_report`: read, matching the keep rule, with a price above
0, each once. They are grouped by every prefix of the spec's group_by fields: with three fields, by the first, by the
first two and by all three. A date field groups by year, because a month holds too few listings for quartiles. The
statistics are market.analysis's price_stats.

Pure, except `write_statistics_csv`, which writes the latest statistics as a CSV file.
"""

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from carousearch.agent.extraction import FieldSpec
from carousearch.market.analysis import PriceStats, price_stats
from carousearch.market.price_ranges import (
    TrackedListing,
    group_value,
    has_price,
    is_kept,
    spec_field,
    unique_by_id,
)
from carousearch.market.tracker_spec import TrackerSpec

MIN_LISTINGS_FOR_QUARTILES = 5  # below it the CSV leaves the mean, p25, median and p75 empty: they would mislead
STATISTIC_COLUMNS = ("listing_count", "mean", "minimum", "p25", "median", "p75", "maximum")


@dataclass(frozen=True)
class GroupStatistics:
    group_values: tuple[str, ...]  # one value per group_by field used, in group_by order; its length is the level
    stats: PriceStats


def statistics_group_value(field: FieldSpec, value: Any) -> str:
    """`price_ranges.group_value`, except that a date field groups by year ("2031")."""
    if field.type == "date" and value is not None:
        return str(value)[:4]
    return group_value(field, value)


def group_statistics(spec: TrackerSpec, tracked: Sequence[TrackedListing]) -> list[GroupStatistics]:
    """For every prefix of `spec.group_by`, the price statistics of each group of kept listings with a price above 0.
    Ordered by level, then by count (largest first), then by the group values."""
    fields = [spec_field(spec, name) for name in spec.group_by]
    prices_by_group: dict[tuple[str, ...], list[float]] = {}
    for item in unique_by_id(tracked):
        if item.facts is None or not is_kept(spec, item) or not has_price(item.row):
            continue
        values = tuple(statistics_group_value(field, item.facts.get(field.name)) for field in fields)
        for level in range(1, len(values) + 1):
            prices_by_group.setdefault(values[:level], []).append(item.row.price)
    statistics = [GroupStatistics(values, price_stats(prices)) for values, prices in prices_by_group.items()]
    return sorted(statistics, key=lambda group: (len(group.group_values), -group.stats.count, group.group_values))


def statistics_rows(
    spec: TrackerSpec, computed_at: datetime, statistics: Sequence[GroupStatistics]
) -> list[dict[str, Any]]:
    """One CSV row per group: `computed_at`, one column per group_by field (empty beyond the group's level), then
    STATISTIC_COLUMNS. Mean, p25, median and p75 are empty below MIN_LISTINGS_FOR_QUARTILES listings; prices are
    rounded to whole dollars."""
    no_groups = dict.fromkeys(spec.group_by)
    return [
        {"computed_at": computed_at.isoformat()}
        | no_groups
        | dict(zip(spec.group_by, group.group_values, strict=False))
        | _statistic_cells(group.stats)
        for group in statistics
    ]


def write_statistics_csv(
    path: Path, spec: TrackerSpec, computed_at: datetime, statistics: Sequence[GroupStatistics]
) -> None:
    """The rows under a header; UTF-8 with a BOM; the parent folder is created."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["computed_at", *spec.group_by, *STATISTIC_COLUMNS])
        writer.writeheader()
        writer.writerows(statistics_rows(spec, computed_at, statistics))


def _statistic_cells(stats: PriceStats) -> dict[str, int | None]:
    """The STATISTIC_COLUMNS of one group, in order; None is an empty cell."""
    has_quartiles = stats.count >= MIN_LISTINGS_FOR_QUARTILES
    return {
        "listing_count": stats.count,
        "mean": round(stats.mean) if has_quartiles else None,
        "minimum": round(stats.minimum),
        "p25": round(stats.p25) if has_quartiles else None,
        "median": round(stats.median) if has_quartiles else None,
        "p75": round(stats.p75) if has_quartiles else None,
        "maximum": round(stats.maximum),
    }
