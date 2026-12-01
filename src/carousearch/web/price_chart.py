"""The price chart of /prices/{name}: one dot per kept listing, price against the tracker's date field by month, one
small panel per section, every panel on the same two axes. Pure: a report in, frozen dataclasses out. Positions are
in the viewBox units of one panel (0 0 320 200), rounded to 1 decimal place. Listings without a month sit in a
"no date" lane at the right edge.
"""

import itertools
import math
from dataclasses import dataclass
from datetime import datetime

from carousearch.market.price_ranges import MONTH_KEY, PriceRangeReport, months_until
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.storage import ListingRow
from carousearch.web.price_view_models import ALL_ROW_LABEL, field_heading, month_label, whole_dollars

VIEW_WIDTH = 320
VIEW_HEIGHT = 200
PLOT_LEFT = 40  # room for the price labels
PLOT_RIGHT = 312  # right edge of the dated area when there is no "no date" lane
PLOT_TOP = 12
PLOT_BOTTOM = 172  # the baseline; year labels sit under it
NO_DATE_LANE_WIDTH = 52  # taken off the right of the dated area when any listing has no month
NO_DATE_LANE_INSET = 18  # the lane's centre, measured in from PLOT_RIGHT
NO_DATE_X = PLOT_RIGHT - NO_DATE_LANE_INSET
MAX_PRICE_TICKS = 5
MAX_LABELLED_YEARS = 6  # more years than this: label every second one

NO_DATE_LABEL = "no date"


@dataclass(frozen=True)
class ChartPoint:  # one listing
    x: float
    y: float
    url: str  # the listing's page
    title: str
    price: str  # "S$6,500"
    when: str  # "Jan 2031 · 49 mo", or "no date"


@dataclass(frozen=True)
class ChartTick:
    position: float  # x for a year tick, y for a price tick
    label: str  # "" for a tick without a label


@dataclass(frozen=True)
class ChartPanel:  # one section
    label: str
    count: int
    points: list[ChartPoint]


@dataclass(frozen=True)
class PlotArea:  # the fixed frame every panel shares, for the template
    width: int = VIEW_WIDTH
    height: int = VIEW_HEIGHT
    left: int = PLOT_LEFT
    right: int = PLOT_RIGHT
    top: int = PLOT_TOP
    bottom: int = PLOT_BOTTOM


@dataclass(frozen=True)
class PriceChart:
    heading: str  # "Price by expiry"
    plot: PlotArea
    panels: list[ChartPanel]
    price_ticks: list[ChartTick]
    year_ticks: list[ChartTick]
    no_date_x: float | None  # the lane's centre; None when every listing has a month


@dataclass(frozen=True)
class DatedListing:
    month_key: str  # "YYYY-MM", or any other key for a listing without a month
    row: ListingRow


@dataclass(frozen=True)
class ChartScale:  # the two axes every panel shares
    first_index: int  # the month index at PLOT_LEFT, a January
    last_index: int  # the month index at dated_right, a January
    dated_right: int  # the right edge of the dated area
    price_step: int
    price_axis_top: int  # the price at PLOT_TOP


def price_chart(report: PriceRangeReport) -> PriceChart | None:
    """The chart of a report: None when no group_by field is a date field or no listing has a month."""
    date_field = date_field_name(report.spec)
    if date_field is None:
        return None
    panels = panel_listings(report, date_field)
    listings = [listing for _, panel in panels for listing in panel]
    month_keys = [listing.month_key for listing in listings if MONTH_KEY.match(listing.month_key)]
    if not month_keys:
        return None
    has_no_date = len(month_keys) < len(listings)
    scale = chart_scale(month_keys, has_no_date, max(listing_price(listing.row) for listing in listings))
    return PriceChart(
        heading=f"Price by {field_heading(date_field)}",
        plot=PlotArea(),
        panels=[chart_panel(label, panel, scale, report.computed_at) for label, panel in panels],
        price_ticks=price_ticks(scale.price_axis_top, scale.price_step),
        year_ticks=year_ticks(scale),
        no_date_x=NO_DATE_X if has_no_date else None,
    )


def date_field_name(spec: TrackerSpec) -> str | None:
    """The first group_by field whose type is date, or None."""
    date_fields = {field.name for field in spec.fields if field.type == "date"}
    return next((name for name in spec.group_by if name in date_fields), None)


def panel_listings(report: PriceRangeReport, date_field: str) -> list[tuple[str, list[DatedListing]]]:
    """Each panel's label and listings: one panel per section when the date field is second, else one "all" panel."""
    if date_field == report.spec.group_by[0]:
        listings = [DatedListing(section.key, row) for section in report.sections for row in section.listings]
        return [(ALL_ROW_LABEL, listings)]
    return [
        (
            month_label(section.key),
            [DatedListing(price_range.key, row) for price_range in section.ranges for row in price_range.listings],
        )
        for section in report.sections
    ]


def chart_scale(month_keys: list[str], has_no_date: bool, highest_price: float) -> ChartScale:
    first_index, last_index = time_range([month_index(key) for key in month_keys])
    step = price_step(highest_price)
    return ChartScale(
        first_index=first_index,
        last_index=last_index,
        dated_right=PLOT_RIGHT - NO_DATE_LANE_WIDTH if has_no_date else PLOT_RIGHT,
        price_step=step,
        price_axis_top=price_axis_top(highest_price, step),
    )


def time_range(month_indexes: list[int]) -> tuple[int, int]:
    """January of the earliest year to January of the year after the latest: never empty, every tick a January."""
    return min(month_indexes) // 12 * 12, (max(month_indexes) // 12 + 1) * 12


def year_ticks(scale: ChartScale) -> list[ChartTick]:
    """One tick per January; every one labelled up to MAX_LABELLED_YEARS + 1 ticks, else every second one."""
    years = range(scale.first_index // 12, scale.last_index // 12 + 1)
    label_every = 1 if len(years) <= MAX_LABELLED_YEARS + 1 else 2
    return [
        ChartTick(month_x(year * 12, scale), str(year) if position % label_every == 0 else "")
        for position, year in enumerate(years)
    ]


def price_step(highest_price: float) -> int:
    """The smallest of 1, 2, 5 × 10^n whose multiples reach the highest price in at most MAX_PRICE_TICKS steps."""
    steps = (multiplier * 10**exponent for exponent in itertools.count() for multiplier in (1, 2, 5))
    return next(step for step in steps if step * MAX_PRICE_TICKS >= highest_price)


def price_axis_top(highest_price: float, step: int) -> int:
    """The first multiple of the step at or above the highest price; one step when the highest price is 0."""
    return step * max(1, math.ceil(highest_price / step))


def price_ticks(axis_top: int, step: int) -> list[ChartTick]:
    return [ChartTick(price_y(value, axis_top), price_tick_label(value)) for value in range(0, axis_top + 1, step)]


def price_tick_label(value: int) -> str:
    """"0", "500", "5k", "7.5k", "10k"."""
    if value >= 1000:
        return f"{value / 1000:g}k"
    return f"{value:g}"


def chart_panel(label: str, listings: list[DatedListing], scale: ChartScale, now: datetime) -> ChartPanel:
    return ChartPanel(label=label, count=len(listings), points=[chart_point(item, scale, now) for item in listings])


def chart_point(listing: DatedListing, scale: ChartScale, now: datetime) -> ChartPoint:
    row = listing.row
    if MONTH_KEY.match(listing.month_key):
        x = month_x(month_index(listing.month_key), scale)
        when = f"{month_label(listing.month_key)} · {months_until(listing.month_key, now)} mo"
    else:
        x, when = NO_DATE_X, NO_DATE_LABEL
    y = price_y(listing_price(row), scale.price_axis_top)
    return ChartPoint(x=x, y=y, url=row.listing_url, title=row.title, price=whole_dollars(row.price), when=when)


def month_index(month_key: str) -> int:
    """"2029-01" as 2029 * 12 + 0: months counted from year 0."""
    year, month = month_key.split("-")
    return int(year) * 12 + int(month) - 1


def month_x(index: int, scale: ChartScale) -> float:
    share = (index - scale.first_index) / (scale.last_index - scale.first_index)
    return round(PLOT_LEFT + share * (scale.dated_right - PLOT_LEFT), 1)


def price_y(price: float, axis_top: int) -> float:
    return round(PLOT_BOTTOM - price / axis_top * (PLOT_BOTTOM - PLOT_TOP), 1)


def listing_price(row: ListingRow) -> float:
    return row.price or 0.0  # a kept listing always has a price: the report sets the others aside
