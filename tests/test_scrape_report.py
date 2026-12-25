from datetime import UTC, datetime

from carousearch.market.category_scrape import BandResult, CategoryScrape, DetailCounts
from carousearch.market.listing_watch import ChangeKind, ListingEvent
from carousearch.market.price_bands import WHOLE_PRICE_RANGE, PriceBand
from carousearch.market.scrape_report import is_band_complete, render_scrape_report

ALL_FETCHED = DetailCounts(fetched=5, already_fresh=0, failed_ids=[], deleted_ids=[])


def band_result(band: PriceBand, reported_total: int, collected: int) -> BandResult:
    return BandResult(band, reported_total, [f"{band.low}-{number}" for number in range(collected)], [])


def scrape_of(
    bands: list[BandResult],
    details: DetailCounts = ALL_FETCHED,
    rechecked_ids: list[str] | None = None,
    events: list[ListingEvent] | None = None,
) -> CategoryScrape:
    return CategoryScrape(
        category_id="1234",
        bands=bands,
        listing_ids=[listing_id for result in bands for listing_id in result.listing_ids],
        rechecked_ids=rechecked_ids or [],
        details=details,
        events=events or [],
    )


def event(kind: ChangeKind, new_value: str | None = None) -> ListingEvent:
    return ListingEvent("1234", "1", datetime(2026, 12, 26, 12, 0, tzinfo=UTC), kind, None, new_value)


def report_lines(**scrape_parts) -> list[str]:
    return render_scrape_report(scrape_of([band_result(WHOLE_PRICE_RANGE, 5, 5)], **scrape_parts)).splitlines()


def test_a_band_is_complete_only_when_the_counts_are_equal() -> None:
    assert is_band_complete(band_result(WHOLE_PRICE_RANGE, 2, 2))
    assert not is_band_complete(band_result(WHOLE_PRICE_RANGE, 2, 1))
    assert not is_band_complete(band_result(WHOLE_PRICE_RANGE, 2, 3))


def test_the_report_when_one_band_is_short() -> None:
    bands = [
        band_result(PriceBand(0, 1000), 212, 212),
        band_result(PriceBand(1000, 2000), 341, 340),
        band_result(PriceBand(16000, None), 120, 120),
    ]
    details = DetailCounts(fetched=660, already_fresh=10, failed_ids=["1234567890", "1234567891"], deleted_ids=[])

    assert render_scrape_report(scrape_of(bands, details)).splitlines() == [
        "Category 1234",
        "Price band            Reported  Collected",
        "S$0 to S$999               212        212",
        "S$1,000 to S$1,999         341        340  differs",
        "S$16,000 and up            120        120",
        "Total                      673        672",
        "Listings: 672 collected of 673 reported, 1 band differs",
        "Details: 660 fetched, 10 already stored, 2 failed (1234567890, 1234567891)",
        "Changes since the last run: none",
    ]


def test_the_report_when_every_band_is_complete() -> None:
    bands = [band_result(PriceBand(0, 1000), 3, 3), band_result(PriceBand(1000, None), 2, 2)]

    report = render_scrape_report(scrape_of(bands))

    assert "Listings: 5 collected of 5 reported, complete, every band matches" in report
    assert "differs" not in report
    assert report.splitlines()[-2] == "Details: 5 fetched, 0 already stored, 0 failed"


def test_a_band_with_more_than_reported_differs_too() -> None:
    bands = [band_result(PriceBand(0, 1000), 3, 4), band_result(PriceBand(1000, None), 2, 1)]

    report = render_scrape_report(scrape_of(bands))

    assert report.count("  differs") == 2
    assert "Listings: 5 collected of 5 reported, 2 bands differ" in report


def test_counts_have_thousands_separators() -> None:
    bands = [band_result(PriceBand(low, low + 1000), 900, 900) for low in (0, 1000)]

    assert "Total                    1,800      1,800" in render_scrape_report(scrape_of(bands))


def test_at_most_twenty_failed_ids_are_listed() -> None:
    failed_ids = [str(number) for number in range(100, 123)]
    details = DetailCounts(fetched=0, already_fresh=0, failed_ids=failed_ids, deleted_ids=[])

    report = render_scrape_report(scrape_of([band_result(WHOLE_PRICE_RANGE, 23, 23)], details))

    assert report.splitlines()[-2].endswith(f"23 failed ({', '.join(failed_ids[:20])} and 3 more)")


def test_an_empty_category() -> None:
    no_details = DetailCounts(fetched=0, already_fresh=0, failed_ids=[], deleted_ids=[])

    assert render_scrape_report(scrape_of([band_result(WHOLE_PRICE_RANGE, 0, 0)], no_details)).splitlines() == [
        "Category 1234",
        "Price band            Reported  Collected",
        "S$0 and up                   0          0",
        "Total                        0          0",
        "Listings: 0 collected of 0 reported, complete, every band matches",
        "Details: 0 fetched, 0 already stored, 0 failed",
        "Changes since the last run: none",
    ]


def test_deleted_listings_are_counted_after_the_failed_ones() -> None:
    details = DetailCounts(fetched=5, already_fresh=0, failed_ids=["7"], deleted_ids=["8", "9"])

    assert "Details: 5 fetched, 0 already stored, 1 failed (7), 2 deleted" in report_lines(details=details)


def test_the_listings_checked_out_of_the_search_have_their_own_line() -> None:
    lines = report_lines(rechecked_ids=["8", "9"])

    assert lines[-3:] == [
        "Details: 5 fetched, 0 already stored, 0 failed",
        "2 listings out of the search checked",
        "Changes since the last run: none",
    ]
    assert not any("out of the search" in line for line in report_lines())


def test_every_kind_of_change_has_a_line_with_statuses_in_their_order() -> None:
    events = [
        event(ChangeKind.STATUS_CHANGED, "deleted"),
        event(ChangeKind.STATUS_CHANGED, "sold"),
        event(ChangeKind.STATUS_CHANGED, "sold"),
        event(ChangeKind.STATUS_CHANGED, "reserved"),
        event(ChangeKind.EDITED),
        event(ChangeKind.PRICE_CHANGED, "7500.0"),
        *[event(ChangeKind.NEW, "open")] * 25,
    ]

    lines = report_lines(events=events)

    assert lines[lines.index("Changes since the last run") :] == [
        "Changes since the last run",
        "New                 25",
        "Price changed        1",
        "Edited               1",
        "Now reserved         1",
        "Now sold             2",
        "Now deleted          1",
    ]


def test_a_kind_of_change_that_did_not_happen_has_no_line() -> None:
    assert report_lines(events=[event(ChangeKind.EDITED)])[-2:] == [
        "Changes since the last run", "Edited               1",
    ]
