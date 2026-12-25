from carousearch.market.category_scrape import BandResult, CategoryScrape, DetailCounts
from carousearch.market.price_bands import WHOLE_PRICE_RANGE, PriceBand
from carousearch.market.scrape_report import is_band_complete, render_scrape_report

ALL_FETCHED = DetailCounts(fetched=5, already_fresh=0, failed_ids=[])


def band_result(band: PriceBand, reported_total: int, collected: int) -> BandResult:
    return BandResult(band, reported_total, [f"{band.low}-{number}" for number in range(collected)])


def scrape_of(bands: list[BandResult], details: DetailCounts = ALL_FETCHED) -> CategoryScrape:
    listing_ids = [listing_id for result in bands for listing_id in result.listing_ids]
    return CategoryScrape(category_id="1234", bands=bands, listing_ids=listing_ids, details=details)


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
    details = DetailCounts(fetched=660, already_fresh=10, failed_ids=["1234567890", "1234567891"])

    assert render_scrape_report(scrape_of(bands, details)).splitlines() == [
        "Category 1234",
        "Price band            Reported  Collected",
        "S$0 to S$999               212        212",
        "S$1,000 to S$1,999         341        340  differs",
        "S$16,000 and up            120        120",
        "Total                      673        672",
        "Listings: 672 collected of 673 reported, 1 band differs",
        "Details: 660 fetched, 10 already stored, 2 failed (1234567890, 1234567891)",
    ]


def test_the_report_when_every_band_is_complete() -> None:
    bands = [band_result(PriceBand(0, 1000), 3, 3), band_result(PriceBand(1000, None), 2, 2)]

    report = render_scrape_report(scrape_of(bands))

    assert "Listings: 5 collected of 5 reported, complete, every band matches" in report
    assert "differs" not in report
    assert report.endswith("Details: 5 fetched, 0 already stored, 0 failed")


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
    details = DetailCounts(fetched=0, already_fresh=0, failed_ids=failed_ids)

    report = render_scrape_report(scrape_of([band_result(WHOLE_PRICE_RANGE, 23, 23)], details))

    assert report.endswith(f"23 failed ({', '.join(failed_ids[:20])} and 3 more)")


def test_an_empty_category() -> None:
    no_details = DetailCounts(fetched=0, already_fresh=0, failed_ids=[])

    assert render_scrape_report(scrape_of([band_result(WHOLE_PRICE_RANGE, 0, 0)], no_details)).splitlines() == [
        "Category 1234",
        "Price band            Reported  Collected",
        "S$0 and up                   0          0",
        "Total                        0          0",
        "Listings: 0 collected of 0 reported, complete, every band matches",
        "Details: 0 fetched, 0 already stored, 0 failed",
    ]
