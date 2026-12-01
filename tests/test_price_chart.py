"""Unit tests for web.price_chart (pure): which reports get a chart, the sections, and the dots' and ticks' positions."""

import pytest
from test_price_ranges import NOW, ONE_FIELD_SPEC, SPEC_VALUES, TWO_FIELD_SPEC, tracked

from carousearch.market.price_ranges import TrackedListing, price_range_report
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.web.price_chart import (
    DATED_LEFT,
    DATED_RIGHT,
    DATED_RIGHT_WITH_LANE,
    NO_DATE_X,
    PLOT_BOTTOM,
    PLOT_TOP,
    PriceChart,
    price_axis_top,
    price_chart,
    price_step,
    price_tick_label,
    price_ticks,
    price_y,
)
from carousearch.web.price_view_models import ALL_ROW_LABEL

DATE_FIRST_SPEC = TrackerSpec.model_validate({**SPEC_VALUES, "group_by": ["expiry", "variant"]})
DATE_ONLY_SPEC = TrackerSpec.model_validate({**SPEC_VALUES, "group_by": ["expiry"]})


def chart_of(spec: TrackerSpec, *items: TrackedListing) -> PriceChart:
    chart = price_chart(price_range_report(spec, list(items), NOW))
    assert chart is not None
    return chart


def test_no_date_field_in_group_by_gives_no_chart() -> None:
    report = price_range_report(ONE_FIELD_SPEC, [tracked("1", 100.0)], NOW)

    assert price_chart(report) is None


def test_no_listing_with_a_month_gives_no_chart() -> None:
    report = price_range_report(TWO_FIELD_SPEC, [tracked("1", 100.0, expiry=None)], NOW)

    assert price_chart(report) is None


def test_two_field_grouping_has_one_section_per_report_section() -> None:
    chart = chart_of(
        TWO_FIELD_SPEC,
        tracked("1", 100.0, variant="A", expiry="2029-01-15"),
        tracked("2", 300.0, variant="A", expiry="2030-06-01"),
        tracked("3", 200.0, variant="B", expiry="2029-03-01"),
    )

    assert chart.heading == "Price by expiry"
    assert [(section.label, section.count) for section in chart.sections] == [("A", 2), ("B", 1)]
    assert [(point.section, point.url) for point in chart.points] == [
        (0, "https://www.carousell.sg/p/1/"),
        (0, "https://www.carousell.sg/p/2/"),
        (1, "https://www.carousell.sg/p/3/"),
    ]
    assert (chart.points[2].title, chart.points[2].price) == ("Listing 3", "S$200")


@pytest.mark.parametrize("spec", [DATE_FIRST_SPEC, DATE_ONLY_SPEC])
def test_date_field_first_has_one_section_with_every_listing(spec: TrackerSpec) -> None:
    chart = chart_of(
        spec,
        tracked("1", 100.0, variant="A", expiry="2029-01-15"),
        tracked("2", 300.0, variant="B", expiry="2030-06-01"),
        tracked("3", 200.0, variant="B", expiry=None),
    )

    assert [(section.label, section.count) for section in chart.sections] == [(ALL_ROW_LABEL, 3)]
    assert [(point.section, point.url) for point in chart.points] == [
        (0, "https://www.carousell.sg/p/1/"),
        (0, "https://www.carousell.sg/p/2/"),
        (0, "https://www.carousell.sg/p/3/"),
    ]


def test_x_follows_the_month() -> None:
    chart = chart_of(
        TWO_FIELD_SPEC,
        tracked("1", 100.0, expiry="2029-01-15"),
        tracked("2", 200.0, expiry="2029-01-20"),
        tracked("3", 300.0, expiry="2030-06-01"),
    )

    january, same_january, later = chart.points
    assert january.x == DATED_LEFT
    assert same_january.x == january.x
    assert later.x > january.x


def test_y_follows_the_price() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 4000.0), tracked("2", 9888.0))

    lower, highest = chart.points
    assert price_y(0, 10000) == PLOT_BOTTOM
    assert highest.y >= PLOT_TOP
    assert highest.y < lower.y < PLOT_BOTTOM


def test_a_listing_without_a_month_sits_in_the_no_date_lane() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0), tracked("2", 200.0, expiry=None))

    dated, undated = chart.points
    assert chart.no_date_x == NO_DATE_X
    assert undated.x == NO_DATE_X
    assert undated.detail == "no date"
    assert dated.x < DATED_RIGHT_WITH_LANE
    assert chart.year_ticks[-1].position == DATED_RIGHT_WITH_LANE


def test_without_undated_listings_there_is_no_lane() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0, expiry="2029-01-15"))

    assert chart.no_date_x is None
    assert chart.year_ticks[-1].position == DATED_RIGHT


def test_year_ticks_run_from_the_first_year_to_the_year_after_the_last() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0, expiry="2029-05-01"), tracked("2", 200.0, expiry="2030-11-01"))

    assert [tick.label for tick in chart.year_ticks] == ["2029", "2030", "2031"]
    assert chart.year_ticks[0].position == DATED_LEFT


def test_up_to_seven_year_ticks_are_all_labelled() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0, expiry="2029-01-01"), tracked("2", 200.0, expiry="2034-01-01"))

    assert [tick.label for tick in chart.year_ticks] == ["2029", "2030", "2031", "2032", "2033", "2034", "2035"]


def test_more_than_seven_year_ticks_label_every_second_one() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0, expiry="2029-01-01"), tracked("2", 200.0, expiry="2035-01-01"))

    assert [tick.label for tick in chart.year_ticks] == ["2029", "", "2031", "", "2033", "", "2035", ""]


@pytest.mark.parametrize(
    ("highest_price", "step", "axis_top", "labels"),
    [
        (15000.0, 5000, 15000, ["0", "5k", "10k", "15k"]),
        (9888.0, 2000, 10000, ["0", "2k", "4k", "6k", "8k", "10k"]),
        (800.0, 200, 800, ["0", "200", "400", "600", "800"]),
        (0.0, 1, 1, ["0", "1"]),
    ],
)
def test_price_axis(highest_price: float, step: int, axis_top: int, labels: list[str]) -> None:
    assert price_step(highest_price) == step
    assert price_axis_top(highest_price, step) == axis_top
    assert [tick.label for tick in price_ticks(axis_top, step)] == labels


def test_price_tick_label() -> None:
    assert [price_tick_label(value) for value in (0, 500, 5000, 7500, 10000)] == ["0", "500", "5k", "7.5k", "10k"]


def test_detail_reads_the_month_and_the_months_left_with_one_section() -> None:
    chart = chart_of(TWO_FIELD_SPEC, tracked("1", 100.0, expiry="2029-01-15"))

    assert chart.points[0].detail == "Jan 2029 · 25 mo"


def test_detail_names_the_section_when_there_are_two() -> None:
    chart = chart_of(
        TWO_FIELD_SPEC, tracked("1", 100.0, variant="A", expiry="2029-01-15"), tracked("2", 200.0, variant="B", expiry=None)
    )

    assert [point.detail for point in chart.points] == ["A · Jan 2029 · 25 mo", "B · no date"]
