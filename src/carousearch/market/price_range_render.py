"""Text and JSON renderings of a `PriceRangeReport`, and the one-line summary of a tracker refresh. Pure functions:
a report or a refresh in, a string out. Prices are shown as whole dollars.
"""

import json
from dataclasses import asdict
from typing import Any

from carousearch.market.price_ranges import PriceRange, PriceRangeReport, PriceRangeSection, months_until
from carousearch.market.tracker import TrackerRefresh
from carousearch.storage import ListingRow
from carousearch.text_render import format_datetime


def render_price_ranges_text(report: PriceRangeReport) -> str:
    """A heading, a counts line, then per section its key, count, low, median and high, with a line per range."""
    lines = [report.spec.title, _counts_line(report)]
    if not report.sections:
        lines.extend(["", "No priced listings to show yet."])
    for section in report.sections:
        lines.extend(["", _stats_line(section.key, section)])
        lines.extend("  " + _stats_line(_range_label(price_range.key, report), price_range) for price_range in section.ranges)
    return "\n".join(lines)


def render_price_ranges_json(report: PriceRangeReport) -> str:
    """The report as indented JSON: the counts, and per section and range its statistics and listings."""
    payload = {
        "name": report.spec.name,
        "title": report.spec.title,
        "computed_at": report.computed_at.isoformat(),
        "harvested_count": report.harvested_count,
        "kept_count": report.kept_count,
        "excluded_count": report.excluded_count,
        "unread_count": report.unread_count,
        "unpriced_count": report.unpriced_count,
        "sections": [_section_json(section, report) for section in report.sections],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def describe_tracker_refresh(refresh: TrackerRefresh) -> str:
    """One line, e.g. '8 pages read, 8 facts saved, 0 failed, 5 waiting'."""
    return (
        f"{refresh.details_fetched} pages read, {refresh.facts_saved} facts saved, "
        f"{len(refresh.failed_listing_ids)} failed, {len(refresh.waiting_listing_ids)} waiting"
    )


def _counts_line(report: PriceRangeReport) -> str:
    details = [
        f"{report.excluded_count} excluded",
        f"{report.unread_count} not read yet",
        f"{report.unpriced_count} without a price",
    ]
    return (
        f"{report.kept_count} of {report.harvested_count} listings ({', '.join(details)}); "
        f"computed {format_datetime(report.computed_at)}"
    )


def _stats_line(label: str, group: PriceRangeSection | PriceRange) -> str:
    stats = group.stats
    return (
        f"{label}  n={stats.count}  low {_money(stats.minimum)}  median {_money(stats.median)}"
        f"  high {_money(stats.maximum)}"
    )


def _range_label(key: str, report: PriceRangeReport) -> str:
    months = months_until(key, report.computed_at)
    return key if months is None else f"{key} ({months} mo)"


def _section_json(section: PriceRangeSection, report: PriceRangeReport) -> dict[str, Any]:
    return {
        "key": section.key,
        "stats": asdict(section.stats),
        "listings": [_listing_json(row) for row in section.listings],
        "ranges": [
            {
                "key": price_range.key,
                "months_until": months_until(price_range.key, report.computed_at),
                "stats": asdict(price_range.stats),
                "listings": [_listing_json(row) for row in price_range.listings],
            }
            for price_range in section.ranges
        ],
    }


def _listing_json(row: ListingRow) -> dict[str, Any]:
    return {"listing_id": row.listing_id, "title": row.title, "price": row.price, "listing_url": row.listing_url}


def _money(price: float) -> str:
    return f"S${round(price):,}"
