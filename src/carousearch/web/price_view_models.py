"""What the /prices templates show: one row per tracker, and one section of a tracker's price ranges at a time, as
chips, a range bar per bar group (a year of month keys) and the section's posts; plus whether Add and Refresh are
offered, a tracker job's progress and the title check. Pure: reports and jobs in, frozen dataclasses out. Prices are
whole dollars; a month key reads "Jan 2029" with the months from now beside it."""

import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from carousearch.market.analysis import PriceStats, price_stats
from carousearch.market.price_ranges import MONTH_KEY, PriceRange, PriceRangeReport, PriceRangeSection, months_until
from carousearch.market.tracker_spec import spec_name_for
from carousearch.storage import ListingRow
from carousearch.text_render import SINGAPORE_TIME
from carousearch.web.price_bars import PriceScale, RangeBar, ScaleTick, price_scale, range_bar, scale_ticks
from carousearch.web.view_models import ErrorMessage

if TYPE_CHECKING:
    from carousearch.web.tracker_jobs import TrackerJob

PRICES_PAGE_URL = "/prices"
SECTION_PARAMETER = "section"
ALL_ROW_LABEL = "all"  # the one bar of a section when the tracker groups by one field

MAX_TITLE_LENGTH = 60  # TrackerSpec.title's max_length
STAGE_WORDS = {"waiting": "Waiting", "searching": "Searching", "drafting": "Drafting fields", "reading": "Reading"}

UNKNOWN_TRACKER_MESSAGE = ErrorMessage("No price tracker has that name.")
TITLE_PROBLEM_MESSAGE = ErrorMessage("Title: 1 to 60 characters, with a letter or digit")
UNKNOWN_TEMPLATE_MESSAGE = ErrorMessage("Pick a tracker to copy")
JOB_RUNNING_MESSAGE = ErrorMessage("A tracker job is running")
NOT_IN_DEMO_MESSAGE = ErrorMessage("Not in the public demo")
ACTIONS_OFF_TEXT = "Add and Refresh are off here"  # no data folder (tests only)


@dataclass(frozen=True)
class TrackerRow:  # one row of /prices
    name: str
    title: str
    url: str
    kept_count: int
    updated: str  # "1 Dec 10:05", or "-" before the first refresh


@dataclass(frozen=True)
class TrackerActions:  # Add and Refresh
    enabled: bool
    note: str  # why they are off, when that is worth saying; "" otherwise


@dataclass(frozen=True)
class TrackerJobView:
    running: bool
    status: str  # "Searching", "Reading 40 of 130"
    error: ErrorMessage | None
    poll_url: str  # "/prices/<name>/job"


@dataclass(frozen=True)
class SectionChip:  # a link to one section of the tracker's page
    label: str
    count: int
    url: str  # "/prices/<name>?section=<key>", the key URL-encoded
    selected: bool


@dataclass(frozen=True)
class BarRow:  # one bar group of the shown section
    label: str  # "2029", "unknown", or the second field's value; "all" when the tracker groups by one field
    anchor: str  # "group-2029": the id of this group's first post
    count: int
    bar: RangeBar
    range: str  # "S$5,800 to S$9,288"; "S$6,000" when lowest and highest are equal
    median: str  # "S$6,500"; "" when the bar has no median tick


@dataclass(frozen=True)
class PostRow:  # one listing of the shown section
    anchor: str  # "group-2029" on the first post of its bar group, else ""
    when: str  # "Jun 2029", or the second field's value; "" when the tracker groups by one field
    months: str  # "30 mo" for a month key, else ""
    price: str
    title: str
    url: str


@dataclass(frozen=True)
class SectionView:  # the one section the page shows
    label: str
    summary: str  # "54 · S$3,500 to S$9,888"
    column: str  # the second group_by field's name, as words; "" when the tracker groups by one field
    ticks: list[ScaleTick]
    bars: list[BarRow]
    posts: list[PostRow]


@dataclass(frozen=True)
class TrackerPageView:
    title: str
    counts: str  # "114 listings · 16 excluded · updated 1 Dec 10:05"
    chips: list[SectionChip]  # empty when the report has fewer than two sections
    section: SectionView | None  # None when the report has no section


@dataclass(frozen=True)
class BarGroup:  # the consecutive ranges of a section that share one bar
    key: str  # bar_group_key of its ranges' keys, or ALL_ROW_LABEL
    stats: PriceStats
    ranges: list[PriceRange]  # in the report's order


def tracker_row(report: PriceRangeReport, updated_at: datetime | None) -> TrackerRow:
    return TrackerRow(
        name=report.spec.name,
        title=report.spec.title,
        url=tracker_url(report.spec.name),
        kept_count=report.kept_count,
        updated=format_updated(updated_at),
    )


def tracker_page_view(report: PriceRangeReport, updated_at: datetime | None, section_key: str | None) -> TrackerPageView:
    column = field_heading(report.spec.group_by[1]) if len(report.spec.group_by) > 1 else ""
    shown = shown_section(report.sections, section_key)
    return TrackerPageView(
        title=report.spec.title,
        counts=counts_line(report, updated_at),
        chips=section_chips(report, shown),
        section=None if shown is None else section_view(shown, column, report.computed_at),
    )


def shown_section(sections: Sequence[PriceRangeSection], section_key: str | None) -> PriceRangeSection | None:
    """The section with this key; otherwise the one with the most listings (the first on a tie); None for none."""
    chosen = next((section for section in sections if section.key == section_key), None)
    if chosen is not None:
        return chosen
    return max(sections, key=lambda section: section.stats.count, default=None)


def section_chips(report: PriceRangeReport, shown: PriceRangeSection | None) -> list[SectionChip]:
    if len(report.sections) < 2:
        return []
    page_url = f"{PRICES_PAGE_URL}/{report.spec.name}"
    return [
        SectionChip(
            label=month_label(section.key),
            count=section.stats.count,
            url=f"{page_url}?{urlencode({SECTION_PARAMETER: section.key})}",
            selected=section is shown,
        )
        for section in report.sections
    ]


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
    stats = section.stats
    scale = price_scale(stats.minimum, stats.maximum)
    groups = bar_groups(section)
    return SectionView(
        label=month_label(section.key),
        summary=f"{stats.count} · {whole_dollars(stats.minimum)} to {whole_dollars(stats.maximum)}",
        column=column,
        ticks=scale_ticks(scale),
        bars=[bar_row(group, scale) for group in groups],
        posts=[post for group in groups for post in group_posts(group, now)],
    )


def bar_groups(section: PriceRangeSection) -> list[BarGroup]:
    """Consecutive ranges with the same bar_group_key; one "all" group for a section without ranges, whose one range
    has the key "" so its posts show no month."""
    if not section.ranges:
        return [BarGroup(ALL_ROW_LABEL, section.stats, [PriceRange("", section.stats, section.listings)])]
    grouped = itertools.groupby(section.ranges, key=lambda price_range: bar_group_key(price_range.key))
    return [bar_group(key, list(ranges)) for key, ranges in grouped]


def bar_group(key: str, ranges: list[PriceRange]) -> BarGroup:
    prices = [row.price for price_range in ranges for row in price_range.listings if row.price is not None]
    return BarGroup(key, price_stats(prices), ranges)  # every kept listing has a price: the filter only narrows the type


def bar_group_key(key: str) -> str:
    """The year of a month key ("2029-06" reads "2029"); any other key as it is."""
    return key[:4] if MONTH_KEY.match(key) else key


def group_anchor(key: str) -> str:
    """"group-2029": an element id, every character outside letters, digits and "-" replaced by "-"."""
    return re.sub(r"[^A-Za-z0-9-]", "-", f"group-{key}")


def bar_row(group: BarGroup, scale: PriceScale) -> BarRow:
    stats = group.stats
    bar = range_bar(stats, scale)
    if stats.minimum == stats.maximum:
        price_range = whole_dollars(stats.minimum)
    else:
        price_range = f"{whole_dollars(stats.minimum)} to {whole_dollars(stats.maximum)}"
    return BarRow(
        label=group.key,
        anchor=group_anchor(group.key),
        count=stats.count,
        bar=bar,
        range=price_range,
        median="" if bar.median is None else whole_dollars(stats.median),
    )


def group_posts(group: BarGroup, now: datetime) -> list[PostRow]:
    """The group's listings range by range, the first one carrying the group's anchor."""
    listings = [(price_range.key, row) for price_range in group.ranges for row in price_range.listings]
    anchor = group_anchor(group.key)
    return [
        post_row(range_key, row, anchor if position == 0 else "", now)
        for position, (range_key, row) in enumerate(listings)
    ]


def post_row(range_key: str, row: ListingRow, anchor: str, now: datetime) -> PostRow:
    months = months_until(range_key, now)
    return PostRow(
        anchor=anchor,
        when=month_label(range_key),
        months="" if months is None else f"{months} mo",
        price=whole_dollars(row.price),
        title=row.title,
        url=row.listing_url,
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


# --- Add and Refresh ----------------------------------------------------------------------------------------------


def tracker_url(name: str) -> str:
    return f"{PRICES_PAGE_URL}/{name}"


def tidy_title(title: str) -> str:
    return " ".join(title.split())


def new_title_problem(title: str) -> ErrorMessage | None:
    """TITLE_PROBLEM_MESSAGE for a tidied title that is empty, longer than TrackerSpec.title allows, or gives no spec
    name; else None."""
    if not title or len(title) > MAX_TITLE_LENGTH or not spec_name_for(title):
        return TITLE_PROBLEM_MESSAGE
    return None


def tracker_actions(public_demo: bool, has_data_dir: bool, missing_key: str | None) -> TrackerActions:
    """Off without a word in public demo mode; off with ACTIONS_OFF_TEXT without a data folder; off with
    "Add and Refresh need <variable> in .env" when the key is missing; else on."""
    if public_demo:
        return TrackerActions(enabled=False, note="")
    if not has_data_dir:
        return TrackerActions(enabled=False, note=ACTIONS_OFF_TEXT)
    if missing_key:
        return TrackerActions(enabled=False, note=f"Add and Refresh need {missing_key} in .env")
    return TrackerActions(enabled=True, note="")


def shown_job(job: "TrackerJob | None") -> TrackerJobView | None:
    """The job's view when it is running or failed; None for no job or a finished one."""
    if job is None or not (job.running or job.error is not None):
        return None
    return tracker_job_view(job)


def tracker_job_view(job: "TrackerJob") -> TrackerJobView:
    return TrackerJobView(
        running=job.running,
        status=job_status(job),
        error=job.error,
        poll_url=f"{tracker_url(job.tracker_name)}/job",
    )


def job_status(job: "TrackerJob") -> str:
    """The stage's word; "Reading 40 of 130" while reading with a known total."""
    word = STAGE_WORDS[job.stage]
    if job.stage == "reading" and job.pages_total:
        return f"{word} {job.pages_done} of {job.pages_total}"
    return word
