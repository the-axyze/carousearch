"""Price bands: whole-dollar price ranges that cut one category into parts Carousell counts exactly.

Carousell shows a search's exact count only below 1,000 ("882"); above that the count is capped and ends in "+"
("1,000+"). A category is therefore counted band by band: a band whose count is capped is split in two until every
count is exact. Bands neither overlap nor leave a gap, so their counts add up to the category's. Pure, no I/O.
"""

from dataclasses import dataclass

from carousearch.filters.schema import SearchRequest, SortOrder

FIRST_SPLIT_PRICE = 1000
SMALLEST_PRICE_STEP = 0.01  # Carousell's price filter takes cents and includes both ends


@dataclass(frozen=True)
class PriceBand:
    """Whole-dollar prices `low <= price < upper`; `upper` None means no upper end."""

    low: int
    upper: int | None


WHOLE_PRICE_RANGE = PriceBand(0, None)


def is_exact_total(total_display: str | None) -> bool:
    """Whether Carousell's shown count is the real count: "882" is, "1,000+" and a missing count are not."""
    return total_display is not None and not total_display.endswith("+")


def split_price_band(band: PriceBand) -> tuple[PriceBand, PriceBand]:
    """The two halves of a band. An open band splits at twice its low end, or at FIRST_SPLIT_PRICE when that is more;
    a closed band splits in the middle. Raises ValueError for a closed band one dollar wide."""
    if band.upper is None:
        middle = max(band.low * 2, FIRST_SPLIT_PRICE)
    elif band.upper - band.low > 1:
        middle = (band.low + band.upper) // 2
    else:
        raise ValueError(f"the price band {band_label(band)} is one dollar wide and cannot be split")
    return PriceBand(band.low, middle), PriceBand(middle, band.upper)


def band_search_request(category_id: str, band: PriceBand, page_size: int) -> SearchRequest:
    """The search for one band of a category: price low to high, `price_min` left out when the band starts at 0,
    `price_max` one cent under `upper` or left out when the band has no upper end."""
    return SearchRequest(
        category=category_id,
        price_min=band.low if band.low > 0 else None,
        price_max=band.upper - SMALLEST_PRICE_STEP if band.upper is not None else None,
        sort=SortOrder.PRICE_LOW_TO_HIGH,
        page_size=page_size,
    )


def band_label(band: PriceBand) -> str:
    """The band as shown in a report: "S$0 to S$999", "S$16,000 and up"."""
    if band.upper is None:
        return f"S${band.low:,} and up"
    return f"S${band.low:,} to S${band.upper - 1:,}"
