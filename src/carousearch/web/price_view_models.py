"""What the /prices templates show: one row per tracker, and a tracker's price ranges. Pure: reports in, frozen
dataclasses out. Prices are whole dollars; a month key reads "Jan 2029" with the months from now beside it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from carousearch.market.analysis import PriceStats
from carousearch.market.price_ranges import MONTH_KEY, PriceRangeReport, PriceRangeSection, months_until
from carousearch.storage import ListingRow
from carousearch.text_render import SINGAPORE_TIME
from carousearch.web.view_models import ErrorMessage

PRICES_PAGE_URL = "/prices"
ALL_ROW_LABEL = "all"  # the one row of a section when the tracker groups by one field

UNKNOWN_TRACKER_MESSAGE = ErrorMessage("No price tracker has that name.")


@dataclass(frozen=True)
class TrackerRow:  # one row of /prices
    title: str
    url: str
    kept_count: int
    updated: str  # "1 Dec 10:05", or "-" before the first refresh


@dataclass(frozen=True)
class ListingLink:
    title: str
    url: str
    price: str


@dataclass(frozen=True)
class PriceRow:  # one table row of a section; opens to its listings
    label: str
    months: str  # "25 mo" for a month key, else ""
    count: int
    low: str
    median: str
    high: str
    listings: list[ListingLink]


@dataclass(frozen=True)
class SectionView:
    label: str
    summary: str  # "12 · S$3,000 to S$5,200"
    column: str  # the second group_by field's name, as words; "" when the tracker groups by one field
    rows: list[PriceRow]


@dataclass(frozen=True)
class TrackerPageView:
    title: str
    counts: str  # "114 listings · 16 excluded · updated 1 Dec 10:05"
    sections: list[SectionView]


def tracker_row(report: PriceRangeReport, updated_at: datetime | None) -> TrackerRow:
    return TrackerRow(
        title=report.spec.title,
        url=f"{PRICES_PAGE_URL}/{report.spec.name}",
        kept_count=report.kept_count,
        updated=format_updated(updated_at),
    )


def tracker_page_view(report: PriceRangeReport, updated_at: datetime | None) -> TrackerPageView:
    column = field_heading(report.spec.group_by[1]) if len(report.spec.group_by) > 1 else ""
    return TrackerPageView(
        title=report.spec.title,
        counts=counts_line(report, updated_at),
        sections=[section_view(section, column, report.computed_at) for section in report.sections],
    )


def counts_line(report: PriceRangeReport, updated_at: datetime | None) -> str:
    parts = [f"{report.kept_count} listings", f"{report.excluded_count} excluded"]
    if report.unread_count:
        parts.append(f"{report.unread_count} not read yet")
    if report.unpriced_count:
        parts.append(f"{report.unpriced_count} without a price")
    if updated_at is not None:
        parts.append(f"updated {format_updated(updated_at)}")
    return " · ".join(parts)


def section_view(section: PriceRangeSection, column: str, now: datetime) -> SectionView:
    if section.ranges:
        rows = [price_row(price_range.key, price_range.stats, price_range.listings, now) for price_range in section.ranges]
    else:
        rows = [price_row(ALL_ROW_LABEL, section.stats, section.listings, now)]
    stats = section.stats
    return SectionView(
        label=month_label(section.key),
        summary=f"{stats.count} · {whole_dollars(stats.minimum)} to {whole_dollars(stats.maximum)}",
        column=column,
        rows=rows,
    )


def price_row(key: str, stats: PriceStats, listings: Sequence[ListingRow], now: datetime) -> PriceRow:
    months = months_until(key, now)
    return PriceRow(
        label=month_label(key),
        months="" if months is None else f"{months} mo",
        count=stats.count,
        low=whole_dollars(stats.minimum),
        median=whole_dollars(stats.median),
        high=whole_dollars(stats.maximum),
        listings=[ListingLink(row.title, row.listing_url, whole_dollars(row.price)) for row in listings],
    )


def field_heading(field_name: str) -> str:
    """A field name as a column heading: "expiry_month" reads "expiry month"."""
    return field_name.replace("_", " ")


def month_label(key: str) -> str:
    """"2029-01" as "Jan 2029"; any other key as it is."""
    match = MONTH_KEY.match(key)
    if match is None:
        return key
    return datetime(int(match.group(1)), int(match.group(2)), 1).strftime("%b %Y")


def format_updated(moment: datetime | None) -> str:
    """"1 Dec 10:05" in Singapore time, or "-"."""
    if moment is None:
        return "-"
    local = moment.astimezone(SINGAPORE_TIME)
    return f"{local.day} {local:%b %H:%M}"


def whole_dollars(price: float | None) -> str:
    return "-" if price is None else f"S${round(price):,}"
