"""Unit tests for web.price_bars (pure): the price scale, its ticks, and each group's range bar on it."""

import pytest

from carousearch.market.analysis import price_stats
from carousearch.web.price_bars import (
    PriceScale,
    RangeBar,
    fenced_maximum,
    price_scale,
    price_tick_label,
    range_bar,
    scale_percent,
    scale_ticks,
)


@pytest.mark.parametrize(
    ("lowest", "highest", "expected"),
    [
        (3500, 9888, PriceScale(low=2000, high=10000, step=2000)),
        (6000, 6000, PriceScale(low=6000, high=8000, step=2000)),  # one price: the step comes from the price
        (0, 0, PriceScale(low=0, high=1, step=1)),
        (10777, 14000, PriceScale(low=10000, high=14000, step=1000)),
    ],
)
def test_price_scale(lowest: float, highest: float, expected: PriceScale) -> None:
    assert price_scale(lowest, highest) == expected


def test_scale_ticks_cover_the_scale_with_end_anchors() -> None:
    ticks = scale_ticks(price_scale(3500, 9888))

    assert [(tick.label, tick.percent, tick.anchor) for tick in ticks] == [
        ("2k", 0, "start"),
        ("4k", 25, "middle"),
        ("6k", 50, "middle"),
        ("8k", 75, "middle"),
        ("10k", 100, "end"),
    ]


SCALE = PriceScale(low=2000, high=10000, step=2000)


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        ([6000], RangeBar(left=50, right=50, median=None)),
        ([4000, 8000], RangeBar(left=25, right=75, median=None)),
        ([4000, 5000, 8000], RangeBar(left=25, right=75, median=37.5)),
    ],
)
def test_range_bar_runs_from_lowest_to_highest_with_a_median_from_three_prices(
    prices: list[float], expected: RangeBar
) -> None:
    assert range_bar(price_stats(prices), SCALE) == expected


def test_price_tick_label() -> None:
    assert [price_tick_label(value) for value in (0, 500, 5000, 7500, 10000)] == ["0", "500", "5k", "7.5k", "10k"]


def test_fenced_maximum_is_the_maximum_when_the_quartiles_are_equal() -> None:
    assert fenced_maximum(price_stats([100, 100, 100, 100, 5000])) == 5000


def test_fenced_maximum_is_the_maximum_inside_the_fence() -> None:
    assert fenced_maximum(price_stats([100, 200, 300, 400, 500])) == 500


def test_fenced_maximum_is_the_fence_when_one_price_is_far_above() -> None:
    stats = price_stats([100, 200, 300, 400, 999999])  # p25 200, p75 400

    assert fenced_maximum(stats) == 400 + 3 * 200


def test_scale_percent_is_clamped_to_the_track() -> None:
    assert scale_percent(20000, SCALE) == 100
    assert scale_percent(0, SCALE) == 0


def test_a_bar_whose_maximum_is_past_the_scale_ends_at_the_track_end() -> None:
    assert range_bar(price_stats([4000, 5000, 999999]), SCALE).right == 100
