import pytest

from carousearch.filters.schema import SortOrder
from carousearch.market.price_bands import (
    WHOLE_PRICE_RANGE,
    PriceBand,
    band_label,
    band_search_request,
    is_exact_total,
    split_price_band,
)


@pytest.mark.parametrize(
    ("total_display", "expected"),
    [("882", True), ("0", True), ("1,000+", False), ("5,000+", False), (None, False)],
)
def test_a_count_is_exact_unless_capped_or_missing(total_display: str | None, expected: bool) -> None:
    assert is_exact_total(total_display) is expected


@pytest.mark.parametrize(
    ("band", "lower_half", "upper_half"),
    [
        (WHOLE_PRICE_RANGE, PriceBand(0, 1000), PriceBand(1000, None)),
        (PriceBand(1000, None), PriceBand(1000, 2000), PriceBand(2000, None)),
        (PriceBand(4000, 8000), PriceBand(4000, 6000), PriceBand(6000, 8000)),
        (PriceBand(5, 8), PriceBand(5, 6), PriceBand(6, 8)),
    ],
)
def test_a_band_splits_into_two_halves(band: PriceBand, lower_half: PriceBand, upper_half: PriceBand) -> None:
    assert split_price_band(band) == (lower_half, upper_half)


@pytest.mark.parametrize("band", [WHOLE_PRICE_RANGE, PriceBand(3000, None), PriceBand(0, 2), PriceBand(7, 1000)])
def test_the_halves_share_a_boundary_and_keep_the_outer_ends(band: PriceBand) -> None:
    lower_half, upper_half = split_price_band(band)

    assert lower_half.low == band.low
    assert lower_half.upper == upper_half.low
    assert upper_half.upper == band.upper
    assert lower_half.low < upper_half.low


def test_a_band_one_dollar_wide_cannot_be_split() -> None:
    with pytest.raises(ValueError, match="cannot be split"):
        split_price_band(PriceBand(5, 6))


def test_a_band_from_zero_sends_only_an_upper_price_one_cent_lower() -> None:
    request = band_search_request("1234", PriceBand(0, 1000), page_size=1)

    assert request.price_min is None
    assert request.price_max == 999.99
    assert request.category == "1234"
    assert request.sort == SortOrder.PRICE_LOW_TO_HIGH
    assert request.page_size == 1


def test_a_band_without_an_upper_end_sends_only_a_lower_price() -> None:
    request = band_search_request("1234", PriceBand(1000, None), page_size=48)

    assert request.price_min == 1000
    assert request.price_max is None
    assert request.page_size == 48


def test_band_labels() -> None:
    assert band_label(PriceBand(0, 1000)) == "S$0 to S$999"
    assert band_label(PriceBand(16000, None)) == "S$16,000 and up"
