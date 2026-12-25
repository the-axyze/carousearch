"""The completeness report of a category scrape: per price band, the count Carousell reported beside the count
collected, then the totals and what happened to the details. Pure functions: a scrape in, a string out.
"""

from carousearch.market.category_scrape import BandResult, CategoryScrape, DetailCounts
from carousearch.market.price_bands import band_label

LABEL_WIDTH = 22
REPORTED_WIDTH = 8
COLLECTED_WIDTH = 11
MAX_FAILED_IDS_SHOWN = 20


def is_band_complete(result: BandResult) -> bool:
    """Collected as many listings as Carousell reported."""
    return len(result.listing_ids) == result.reported_total


def render_scrape_report(scrape: CategoryScrape) -> str:
    """A line per band with "differs" where the counts do not match, the totals, and the detail counts."""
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
    return f"{line} ({_failed_ids_text(details.failed_ids)})" if details.failed_ids else line


def _failed_ids_text(failed_ids: list[str]) -> str:
    shown = ", ".join(failed_ids[:MAX_FAILED_IDS_SHOWN])
    hidden_count = len(failed_ids) - MAX_FAILED_IDS_SHOWN
    return f"{shown} and {hidden_count:,} more" if hidden_count > 0 else shown
