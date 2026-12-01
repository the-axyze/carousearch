"""The price scale of one section of /prices/{name} and each bar group's range bar on it. Pure: prices and price
statistics in, frozen dataclasses out. Positions are percentages of the bar track's width, rounded to 2 decimal
places, so the bars stretch from a phone to a desktop."""

import itertools
import math
from dataclasses import dataclass

from carousearch.market.analysis import PriceStats

MAX_SCALE_STEPS = 5
MEDIAN_MINIMUM_COUNT = 3  # a median tick needs at least this many prices
FENCE_SPREADS = 3  # the scale's top is at most this many interquartile ranges above the upper quartile


@dataclass(frozen=True)
class PriceScale:  # the price range a section's bars are drawn against
    low: int  # a multiple of step, at or below the lowest price
    high: int  # a multiple of step above low, at or above the highest price
    step: int


@dataclass(frozen=True)
class ScaleTick:
    percent: float  # position along the track, 0 to 100
    label: str  # "2k"
    anchor: str  # SVG text-anchor: "start" for the first tick, "end" for the last, else "middle"


@dataclass(frozen=True)
class RangeBar:  # one group's bar, in percent of the track
    left: float  # the lowest price
    right: float  # the highest price; equal to left for a single price
    median: float | None  # None with fewer than MEDIAN_MINIMUM_COUNT prices


def fenced_maximum(stats: PriceStats) -> float:
    """The highest price the scale should reach: the maximum, or the upper quartile plus FENCE_SPREADS interquartile
    ranges when that is lower and the quartiles differ."""
    spread = stats.p75 - stats.p25
    if spread <= 0:
        return stats.maximum
    return min(stats.maximum, stats.p75 + FENCE_SPREADS * spread)


def price_scale(lowest: float, highest: float) -> PriceScale:
    """Round multiples of a step around the prices; with one price the step comes from the price itself."""
    step = scale_step(highest - lowest or highest or 1)
    low = math.floor(lowest / step) * step
    high = max(math.ceil(highest / step) * step, low + step)
    return PriceScale(low=low, high=high, step=step)


def scale_step(span: float) -> int:
    """The smallest of 1, 2, 5 × 10^n that covers the span in at most MAX_SCALE_STEPS steps."""
    steps = (multiplier * 10**exponent for exponent in itertools.count() for multiplier in (1, 2, 5))
    return next(step for step in steps if step * MAX_SCALE_STEPS >= span)


def scale_ticks(scale: PriceScale) -> list[ScaleTick]:
    """One tick per multiple of the step from low to high, both ends included."""
    values = range(scale.low, scale.high + 1, scale.step)
    return [
        ScaleTick(scale_percent(value, scale), price_tick_label(value), tick_anchor(position, len(values)))
        for position, value in enumerate(values)
    ]


def tick_anchor(position: int, tick_count: int) -> str:
    if position == 0:
        return "start"
    if position == tick_count - 1:
        return "end"
    return "middle"


def scale_percent(price: float, scale: PriceScale) -> float:
    return round(min(100.0, max(0.0, (price - scale.low) / (scale.high - scale.low) * 100)), 2)


def range_bar(stats: PriceStats, scale: PriceScale) -> RangeBar:
    """The bar from the lowest to the highest price, with a median tick from MEDIAN_MINIMUM_COUNT prices up."""
    median = scale_percent(stats.median, scale) if stats.count >= MEDIAN_MINIMUM_COUNT else None
    return RangeBar(left=scale_percent(stats.minimum, scale), right=scale_percent(stats.maximum, scale), median=median)


def price_tick_label(value: int) -> str:
    """"0", "500", "5k", "7.5k", "10k"."""
    if value >= 1000:
        return f"{value / 1000:g}k"
    return f"{value:g}"
