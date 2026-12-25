"""The report of a category scrape: per price band, the count Carousell reported beside the count collected, then the
totals, what happened to the details and what changed since the last run. Pure functions: a scrape in, a string out.
"""

from collections.abc import Sequence

from carousearch.market.category_scrape import BandResult, CategoryScrape, DetailCounts
from carousearch.market.listing_watch import ChangeKind, ListingEvent, ListingStatus
from carousearch.market.price_bands import band_label

LABEL_WIDTH = 22
REPORTED_WIDTH = 8
COLLECTED_WIDTH = 11
CHANGE_LABEL_WIDTH = 16
CHANGE_COUNT_WIDTH = 6
MAX_FAILED_IDS_SHOWN = 20


def is_band_complete(result: BandResult) -> bool:
    """Collected as many listings as Carousell reported."""
    return len(result.listing_ids) == result.reported_total


def render_scrape_report(scrape: CategoryScrape) -> str:
    """A line per band with "differs" where the counts do not match, the totals, the detail counts and the changes."""
    reported = sum(result.reported_total for result in scrape.bands)
    collected = len(scrape.listing_ids)
    return "\n".join(
        [
            f"Category {scrape.category_id}",
            _table_line("Price band", "Reported", "Collected"),
            *[_band_line(result) for result in scrape.bands],
            _table_line("Total", f"{reported:,}", f"{collected:,}"),
            f"Listings: {collected:,} collected of {reported:,} reported, {_completeness(scrape.bands)}",
            _details_line(scrape.details),
            *_rechecked_lines(scrape.rechecked_ids),
            *_change_lines(scrape.events),
        ]
    )


def _table_line(label: str, reported: str, collected: str) -> str:
    return label.ljust(LABEL_WIDTH) + reported.rjust(REPORTED_WIDTH) + collected.rjust(COLLECTED_WIDTH)


def _band_line(result: BandResult) -> str:
    line = _table_line(band_label(result.band), f"{result.reported_total:,}", f"{len(result.listing_ids):,}")
    return line if is_band_complete(result) else line + "  differs"


def _completeness(bands: list[BandResult]) -> str:
    differing = sum(not is_band_complete(result) for result in bands)
    if differing == 0:
        return "complete, every band matches"
    return "1 band differs" if differing == 1 else f"{differing:,} bands differ"


def _details_line(details: DetailCounts) -> str:
    line = (
        f"Details: {details.fetched:,} fetched, {details.already_fresh:,} already stored, "
        f"{len(details.failed_ids):,} failed"
    )
    if details.failed_ids:
        line += f" ({_failed_ids_text(details.failed_ids)})"
    if details.deleted_ids:
        line += f", {len(details.deleted_ids):,} deleted"
    return line


def _failed_ids_text(failed_ids: list[str]) -> str:
    shown = ", ".join(failed_ids[:MAX_FAILED_IDS_SHOWN])
    hidden_count = len(failed_ids) - MAX_FAILED_IDS_SHOWN
    return f"{shown} and {hidden_count:,} more" if hidden_count > 0 else shown


def _rechecked_lines(rechecked_ids: list[str]) -> list[str]:
    return [f"{len(rechecked_ids):,} listings out of the search checked"] if rechecked_ids else []


def _change_lines(events: Sequence[ListingEvent]) -> list[str]:
    """A heading and one line per kind of change that happened, or a single line when nothing did."""
    if not events:
        return ["Changes since the last run: none"]
    kinds = [event.kind for event in events]
    new_statuses = [event.new_value for event in events if event.kind is ChangeKind.STATUS_CHANGED]
    counts = [
        ("New", kinds.count(ChangeKind.NEW)),
        ("Price changed", kinds.count(ChangeKind.PRICE_CHANGED)),
        ("Edited", kinds.count(ChangeKind.EDITED)),
        *[(f"Now {status.value}", new_statuses.count(status.value)) for status in ListingStatus],
    ]
    return ["Changes since the last run", *[_change_line(label, count) for label, count in counts if count]]


def _change_line(label: str, count: int) -> str:
    return label.ljust(CHANGE_LABEL_WIDTH) + f"{count:,}".rjust(CHANGE_COUNT_WIDTH)
