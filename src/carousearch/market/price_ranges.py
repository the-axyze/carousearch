"""Price ranges per group of a tracker's listings. Pure: tracked listings and the current time come in, a report
goes out.

The order of operations is fixed: de-duplicate by listing id, set aside listings not read yet, apply the keep rule
(a null value does not match), set aside listings without a price above 0, then group by the spec's first field
(sections) and second field (ranges). The counts add up: harvested = kept + excluded + unread + unpriced. There is
no outlier removal: the keep rule and the searches' price_min do that job, and every listing stays visible under its
group. Statistics are market.analysis's price_stats.

A spec may name a third group_by field. The report does nothing with it: it groups by the first two. With three, the
first field splits the tracker into groups (`has_group_index`), and `group_report` gives one group's report, grouped
by the other two. `excluded_listings` lists the read listings the keep rule set aside.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from carousearch.agent.extraction import FieldSpec
from carousearch.market.analysis import UNKNOWN_KEY, PriceStats, price_stats
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.storage import ListingRow
from carousearch.text_render import SINGAPORE_TIME

MONTH_KEY = re.compile(r"^(\d{4})-(\d{2})$")


@dataclass(frozen=True)
class TrackedListing:
    row: ListingRow
    facts: dict[str, Any] | None  # None: not read yet


@dataclass(frozen=True)
class PriceRange:  # one value of the second group_by field inside a section
    key: str
    stats: PriceStats
    listings: list[ListingRow]  # price ascending


@dataclass(frozen=True)
class PriceRangeSection:  # one value of the first group_by field
    key: str
    stats: PriceStats
    listings: list[ListingRow]  # price ascending
    ranges: list[PriceRange]  # empty when group_by has one field


@dataclass(frozen=True)
class PriceRangeReport:
    spec: TrackerSpec
    harvested_count: int
    kept_count: int
    excluded_count: int  # the keep rule did not match
    unread_count: int  # no facts yet
    unpriced_count: int  # kept, but no price above 0
    sections: list[PriceRangeSection]
    computed_at: datetime


def price_range_report(spec: TrackerSpec, tracked: Sequence[TrackedListing], now: datetime) -> PriceRangeReport:
    """Group the kept, priced listings by the spec's group_by fields and compute each group's price statistics."""
    unique = unique_by_id(tracked)
    read = [item for item in unique if item.facts is not None]
    kept = [item for item in read if is_kept(spec, item)]
    priced = sorted((item for item in kept if has_price(item.row)), key=lambda item: _price(item.row))
    return PriceRangeReport(
        spec=spec,
        harvested_count=len(unique),
        kept_count=len(priced),
        excluded_count=len(read) - len(kept),
        unread_count=len(unique) - len(read),
        unpriced_count=len(kept) - len(priced),
        sections=_sections(spec, priced),
        computed_at=now,
    )


def unique_by_id(tracked: Sequence[TrackedListing]) -> list[TrackedListing]:
    """The listings with each id once, first occurrence first."""
    seen_ids: set[str] = set()
    unique: list[TrackedListing] = []
    for item in tracked:
        if item.row.listing_id not in seen_ids:
            seen_ids.add(item.row.listing_id)
            unique.append(item)
    return unique


def is_kept(spec: TrackerSpec, item: TrackedListing) -> bool:
    """Whether the keep rule matches the listing (a null value does not); every listing without a rule."""
    if spec.keep is None:
        return True
    value = (item.facts or {}).get(spec.keep.field)
    return value is not None and value in spec.keep.values


def has_price(row: ListingRow) -> bool:
    """A listed price above 0: a price of 0 is not a price."""
    return row.price is not None and row.price > 0


def spec_field(spec: TrackerSpec, name: str) -> FieldSpec:
    """The spec's field with this name."""
    return next(field for field in spec.fields if field.name == name)


def group_value(field: FieldSpec, value: Any) -> str:
    """The group a fact value falls in: a date field by month ("YYYY-MM"), a text field in capitals with single
    spaces, a missing value "unknown"."""
    if value is None:
        return UNKNOWN_KEY
    if field.type == "date":
        return str(value)[:7]
    if field.type == "str":
        return " ".join(str(value).split()).upper() or UNKNOWN_KEY
    return str(value)


def has_group_index(spec: TrackerSpec) -> bool:
    """A spec with three group_by fields: its first field splits the tracker into groups shown one at a time."""
    return len(spec.group_by) == 3


def listings_in_group(spec: TrackerSpec, tracked: Sequence[TrackedListing], group_key: str) -> list[TrackedListing]:
    """The read listings whose value of the first group_by field falls in `group_key`."""
    field = spec_field(spec, spec.group_by[0])
    return [
        item
        for item in tracked
        if item.facts is not None and group_value(field, item.facts.get(field.name)) == group_key
    ]


def group_report(
    spec: TrackerSpec, tracked: Sequence[TrackedListing], group_key: str, now: datetime
) -> PriceRangeReport:
    """The report of one group of the first group_by field, grouped by the remaining fields. Its counts are the
    group's own; its spec is a copy of `spec` with the first group_by field left out."""
    narrowed = spec.model_copy(update={"group_by": spec.group_by[1:]})
    return price_range_report(narrowed, listings_in_group(spec, tracked, group_key), now)


def excluded_listings(spec: TrackerSpec, tracked: Sequence[TrackedListing]) -> list[TrackedListing]:
    """The read listings the keep rule did not match, de-duplicated by id, ordered by the keep field's group value
    and then by price (no price last). Empty without a keep rule."""
    if spec.keep is None:
        return []
    read = [item for item in unique_by_id(tracked) if item.facts is not None]
    excluded = sorted((item for item in read if not is_kept(spec, item)), key=_price_order)
    return [item for _, members in _grouped(spec_field(spec, spec.keep.field), excluded) for item in members]


def months_until(month_key: str, now: datetime) -> int | None:
    """Whole months from now's month (Singapore time) to a "YYYY-MM" key; negative for a past month, None for a key
    that is not a month."""
    match = MONTH_KEY.match(month_key)
    if match is None:
        return None
    local_now = now.astimezone(SINGAPORE_TIME)
    return (int(match.group(1)) - local_now.year) * 12 + int(match.group(2)) - local_now.month


def _sections(spec: TrackerSpec, priced: list[TrackedListing]) -> list[PriceRangeSection]:
    section_field, *range_fields = [spec_field(spec, name) for name in spec.group_by]
    sections: list[PriceRangeSection] = []
    for key, members in _grouped(section_field, priced):
        ranges: list[PriceRange] = []
        if range_fields:
            ranges = [_price_range(range_key, items) for range_key, items in _grouped(range_fields[0], members)]
        rows = [item.row for item in members]
        sections.append(PriceRangeSection(key=key, stats=_stats(rows), listings=rows, ranges=ranges))
    return sections


def _price_range(key: str, members: list[TrackedListing]) -> PriceRange:
    rows = [item.row for item in members]
    return PriceRange(key=key, stats=_stats(rows), listings=rows)


def _grouped(field: FieldSpec, items: list[TrackedListing]) -> list[tuple[str, list[TrackedListing]]]:
    """Items by their group value, keys sorted with "unknown" last; each group keeps the items' order."""
    groups: dict[str, list[TrackedListing]] = {}
    for item in items:
        groups.setdefault(group_value(field, (item.facts or {}).get(field.name)), []).append(item)
    return [(key, groups[key]) for key in sorted(groups, key=lambda key: (key == UNKNOWN_KEY, key))]


def _price_order(item: TrackedListing) -> tuple[bool, float]:
    """Price ascending, no price last."""
    return (item.row.price is None, float(item.row.price or 0))


def _stats(rows: list[ListingRow]) -> PriceStats:
    return price_stats([_price(row) for row in rows])


def _price(row: ListingRow) -> float:
    assert row.price is not None
    return float(row.price)
