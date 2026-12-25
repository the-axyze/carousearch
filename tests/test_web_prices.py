"""The /prices pages through FastAPI's TestClient, over a temporary data folder holding a seeded database and one
tracker spec; and their pure view models. No network, no model calls."""

import asyncio
import json
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_price_ranges import tracked

from carousearch import storage
from carousearch.carousell.parse import parse_search_response
from carousearch.config import DATABASE_FILE_NAME, DEFAULT_TRACKER_MODEL, ScreeningSettings
from carousearch.filters.schema import SearchRequest
from carousearch.market.facts import fields_key
from carousearch.market.hashing import search_request_hash
from carousearch.market.price_ranges import TrackedListing, excluded_listings, price_range_report
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.screening.pipeline import ScreeningServices
from carousearch.web.app import WebSettings, create_app
from carousearch.web.price_bars import RangeBar
from carousearch.web.price_view_models import (
    ACTIONS_OFF_TEXT,
    TITLE_PROBLEM_MESSAGE,
    CountPart,
    SectionView,
    TrackerActions,
    TrackerPageView,
    count_parts,
    excluded_page_view,
    field_heading,
    format_updated,
    job_status,
    month_label,
    new_title_problem,
    shown_job,
    tracker_actions,
    tracker_page_view,
    tracker_row,
    whole_dollars,
)
from carousearch.web.services import WebServices
from carousearch.web.tracker_jobs import JobStage, TrackerJob
from carousearch.web.view_models import ErrorMessage

from fixture_files import load_json_fixture
from tracker_examples import WATCHED_CATEGORY, seed_watched_listings

NOW = datetime(2026, 12, 1, 2, 5, tzinfo=UTC)  # 10:05 in Singapore
HARVESTED_AT = NOW - timedelta(hours=1)  # 09:05 in Singapore

SPEC_VALUES: dict[str, Any] = {
    "name": "test-tracker",
    "title": "Test tracker",
    "searches": [{"query": "test item"}],
    "fields": [
        {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers."},
        {"name": "variant", "type": "enum", "enum_values": ["A", "B"], "hint": "The variant stated."},
        {"name": "expiry", "type": "date", "hint": "The expiry date stated."},
    ],
    "keep": {"field": "kind", "values": ["whole"]},
    "group_by": ["variant", "expiry"],
}
SPEC = TrackerSpec.model_validate(SPEC_VALUES)
THREE_FIELD_SPEC_VALUES: dict[str, Any] = {
    **SPEC_VALUES,
    "name": "sweep-tracker",
    "title": "Sweep tracker",
    "fields": [*SPEC_VALUES["fields"], {"name": "item", "type": "str", "hint": "The item stated."}],
    "group_by": ["item", "variant", "expiry"],
}
THREE_FIELD_SPEC = TrackerSpec.model_validate(THREE_FIELD_SPEC_VALUES)


class Clock:
    def __call__(self) -> datetime:
        return NOW


class RecordingCarousell:
    """Records every call; the price pages must make none."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def search(self, request):
        self.calls.append("search")
        raise AssertionError("the price pages never search")

    def get_listing(self, listing_id):
        self.calls.append("get_listing")
        raise AssertionError("the price pages never fetch details")


def seed_data_folder(data_dir: Path) -> list[str]:
    """One tracker spec, a finished harvest of its search, and facts for four of its five listings."""
    (data_dir / "trackers").mkdir(parents=True)
    (data_dir / "trackers" / "test-tracker.json").write_text(json.dumps(SPEC_VALUES), encoding="utf-8")
    listings = parse_search_response(load_json_fixture("search_price_condition.json")).listings
    listings = [listing.model_copy(update={"title": f"Listing {index}"}) for index, listing in enumerate(listings)]
    listing_ids = [listing.id for listing in listings]
    request = SearchRequest(query="test item").model_copy(update={"page_size": SPEC.limits.page_size})
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        storage.upsert_listings(connection, listings, HARVESTED_AT)
        run_id = storage.create_harvest_run(connection, request, search_request_hash(request), HARVESTED_AT)
        storage.add_run_listings(connection, run_id, listing_ids, 0)
        storage.finish_harvest_run(connection, run_id, HARVESTED_AT, 1, len(listing_ids), "no_more_pages")
        key = fields_key(SPEC.fields, DEFAULT_TRACKER_MODEL)
        facts = [
            {"kind": "whole", "variant": "A", "expiry": "2029-01-15"},
            {"kind": "whole", "variant": "A", "expiry": "2029-01-20"},
            {"kind": "whole", "variant": "B", "expiry": None},
            {"kind": "part", "variant": "A", "expiry": None},
        ]
        for listing_id, listing_facts in zip(listing_ids, facts, strict=False):
            storage.save_listing_facts(connection, key, listing_id, listing_facts, HARVESTED_AT)
    return listing_ids


def seed_sweep_tracker(data_dir: Path, listing_ids: list[str]) -> None:
    """A second spec over the same harvest, with three group fields, and its facts for four of the five listings:
    item X has two kept listings and one excluded, item Y one kept."""
    path = data_dir / "trackers" / "sweep-tracker.json"
    path.write_text(json.dumps(THREE_FIELD_SPEC_VALUES), encoding="utf-8")
    facts = [
        {"kind": "whole", "variant": "A", "expiry": "2029-01-15", "item": "x"},
        {"kind": "whole", "variant": "B", "expiry": "2029-01-20", "item": " X "},
        {"kind": "whole", "variant": "A", "expiry": None, "item": "y"},
        {"kind": "part", "variant": "A", "expiry": None, "item": "x"},
    ]
    key = fields_key(THREE_FIELD_SPEC.fields, DEFAULT_TRACKER_MODEL)
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        for listing_id, listing_facts in zip(listing_ids, facts, strict=False):
            storage.save_listing_facts(connection, key, listing_id, listing_facts, HARVESTED_AT)


def build_services(data_dir: Path | None) -> tuple[WebServices, RecordingCarousell]:
    carousell = RecordingCarousell()
    screening = ScreeningServices(client=carousell, store=None, resolver=None, clock=Clock())
    services = WebServices(carousell=carousell, screening=screening, price_lookup_enabled=False, data_dir=data_dir)
    return services, carousell


def open_client(services: WebServices) -> TestClient:
    settings = WebSettings(data_dir=Path("unused"), screening=ScreeningSettings())
    return TestClient(create_app(settings, services_factory=lambda: services))


# --- the pages ----------------------------------------------------------------------------------------------------


def test_the_list_page_shows_each_tracker(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, carousell = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices")

    assert response.status_code == 200
    assert '<a href="/prices/test-tracker">Test tracker</a>' in response.text
    assert '<td class="prices-number">3</td>' in response.text
    assert "1 Dec 09:05" in response.text
    assert carousell.calls == []


def test_the_report_page_shows_the_largest_section_with_bars_and_posts(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    services, carousell = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/test-tracker")

    page = response.text
    assert response.status_code == 200
    assert "<h2 class=\"prices-heading\">Test tracker</h2>" in page
    assert (
        '3 listings · <a href="/prices/test-tracker/excluded">1 excluded</a> · 1 not read yet · updated 1 Dec 09:05'
    ) in page
    assert (
        '<a class="prices-chip is-selected" href="/prices/test-tracker?section=A" aria-current="true">'
        'A <span class="muted">2</span></a>'
    ) in page
    assert '<a class="prices-chip" href="/prices/test-tracker?section=B">B <span class="muted">1</span></a>' in page
    assert '<h3 class="prices-section-heading">A <span class="muted">2 · ' in page
    assert ">expiry<" in page
    assert page.count('<div class="prices-bar-row') == 2  # the head and the one 2029 bar
    assert '<a class="prices-bar-label" href="#group-2029">2029</a>' in page
    assert page.count('<li class="prices-post"') == 2
    assert '<li class="prices-post" id="group-2029">' in page
    assert "Jan 2029 <span class=\"muted prices-months\">25 mo</span>" in page
    for listing_id in listing_ids[:2]:
        assert f'{listing_id}/" target="_blank" rel="noopener noreferrer"' in page
    assert f"{listing_ids[2]}/" not in page
    assert "S$579" in page
    assert carousell.calls == []


def test_a_watched_trackers_page_shows_when_its_category_was_last_checked(tmp_path: Path) -> None:
    values = {**SPEC_VALUES, "name": "watched-tracker", "searches": [], "watched_category": WATCHED_CATEGORY}
    (tmp_path / "trackers").mkdir()
    (tmp_path / "trackers" / "watched-tracker.json").write_text(json.dumps(values), encoding="utf-8")
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        seed_watched_listings(connection, ["1", "2"], HARVESTED_AT)
    services, carousell = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/watched-tracker")

    assert response.status_code == 200
    assert "2 not read yet · updated 1 Dec 09:05" in response.text
    assert carousell.calls == []


def test_a_section_parameter_shows_that_section_and_selects_its_chip(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker", params={"section": "B"}).text

    assert '<a class="prices-chip is-selected" href="/prices/test-tracker?section=B" aria-current="true">' in page
    assert '<a class="prices-chip" href="/prices/test-tracker?section=A">' in page
    assert '<h3 class="prices-section-heading">B <span class="muted">1 · ' in page
    assert '<a class="prices-bar-label" href="#group-unknown">unknown</a>' in page
    assert page.count('<li class="prices-post"') == 1
    assert f'{listing_ids[2]}/" target="_blank"' in page


def test_an_unknown_section_parameter_shows_the_default_section(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/test-tracker", params={"section": "nope"})

    assert response.status_code == 200
    assert '<h3 class="prices-section-heading">A <span class="muted">2 · ' in response.text


def test_a_three_field_tracker_shows_one_bar_per_item_linking_to_its_page(tmp_path: Path) -> None:
    seed_sweep_tracker(tmp_path, seed_data_folder(tmp_path))
    services, carousell = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/sweep-tracker")

    page = response.text
    assert response.status_code == 200
    assert '<h2 class="prices-heading">Sweep tracker</h2>' in page
    assert "prices-back" not in page
    assert '<a href="/prices/sweep-tracker/excluded">1 excluded</a>' in page
    assert "prices-chip" not in page
    assert '<div class="prices-bars prices-bars-wide">' in page
    assert page.count('<div class="prices-bar-row') == 3  # the head, X and Y
    assert '<span class="prices-bar-label">item</span>' in page
    assert '<a class="prices-bar-label" href="/prices/sweep-tracker?group=X">X</a>' in page
    assert '<a class="prices-bar-label" href="/prices/sweep-tracker?group=Y">Y</a>' in page
    assert "prices-section-heading" not in page
    assert "prices-post" not in page
    assert carousell.calls == []


def test_a_group_parameter_shows_that_items_page(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    seed_sweep_tracker(tmp_path, listing_ids)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/sweep-tracker", params={"group": "X"}).text

    assert '<p class="prices-back"><a href="/prices/sweep-tracker">‹ Sweep tracker</a></p>' in page
    assert "prices-bars-wide" not in page
    assert '<h2 class="prices-heading">Sweep tracker · X</h2>' in page
    assert '2 listings · <a href="/prices/sweep-tracker/excluded?group=X">1 excluded</a>' in page
    assert '<a class="prices-chip is-selected" href="/prices/sweep-tracker?group=X&amp;section=A"' in page
    assert '<a class="prices-chip" href="/prices/sweep-tracker?group=X&amp;section=B">' in page
    assert '<h3 class="prices-section-heading">A <span class="muted">1 · ' in page
    assert '<a class="prices-bar-label" href="#group-2029">2029</a>' in page
    assert page.count('<li class="prices-post"') == 1
    assert f'{listing_ids[0]}/" target="_blank"' in page


def test_an_unknown_group_shows_no_section(tmp_path: Path) -> None:
    seed_sweep_tracker(tmp_path, seed_data_folder(tmp_path))
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/sweep-tracker", params={"group": "nope"})

    assert response.status_code == 200
    assert "0 listings · 0 excluded" in response.text
    assert "prices-section" not in response.text


def test_a_two_field_tracker_ignores_the_group_parameter(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker", params={"group": "A"}).text

    assert '<h2 class="prices-heading">Test tracker</h2>' in page
    assert "prices-back" not in page
    assert '<div class="prices-bars">' in page
    assert '<a class="prices-chip is-selected" href="/prices/test-tracker?section=A" aria-current="true">' in page
    assert '<a href="/prices/test-tracker/excluded">1 excluded</a>' in page


def test_the_excluded_page_lists_the_listings_the_keep_rule_set_aside(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    services, carousell = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/test-tracker/excluded")

    page = response.text
    assert response.status_code == 200
    assert '<p class="prices-back"><a href="/prices/test-tracker">‹ Test tracker</a></p>' in page
    assert '<h2 class="prices-heading">Excluded <span class="muted">1</span></h2>' in page
    assert page.count('<li class="prices-post"') == 1
    assert '<span class="prices-post-when">part</span>' in page
    assert '<span class="prices-money">S$565</span>' in page
    assert f'{listing_ids[3]}/" target="_blank" rel="noopener noreferrer">Listing 3</a>' in page
    assert carousell.calls == []


def test_the_excluded_page_of_a_group_lists_only_that_groups(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    seed_sweep_tracker(tmp_path, listing_ids)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        item_x = client.get("/prices/sweep-tracker/excluded", params={"group": "X"}).text
        item_y = client.get("/prices/sweep-tracker/excluded", params={"group": "Y"}).text

    assert '<p class="prices-back"><a href="/prices/sweep-tracker?group=X">‹ Sweep tracker · X</a></p>' in item_x
    assert f'{listing_ids[3]}/" target="_blank"' in item_x
    assert '<h2 class="prices-heading">Excluded <span class="muted">0</span></h2>' in item_y
    assert '<li class="prices-post"' not in item_y


def test_the_excluded_page_of_an_unknown_tracker_is_404(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/no-such-tracker/excluded")

    assert response.status_code == 404
    assert "No price tracker has that name." in response.text


def test_the_excluded_page_escapes_a_title(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        connection.execute("UPDATE listings SET title = ? WHERE listing_id = ?", ("Listing <3>", listing_ids[3]))
        connection.commit()
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker/excluded").text

    assert "Listing <3>" not in page
    assert 'rel="noopener noreferrer">Listing &lt;3&gt;</a>' in page


def test_a_tracker_without_a_keep_rule_excludes_nothing(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    no_keep_rule = {**SPEC_VALUES, "keep": None}
    (tmp_path / "trackers" / "test-tracker.json").write_text(json.dumps(no_keep_rule), encoding="utf-8")
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker/excluded").text

    assert '<h2 class="prices-heading">Excluded <span class="muted">0</span></h2>' in page
    assert '<li class="prices-post"' not in page


def test_a_listing_title_is_escaped_in_the_posts(tmp_path: Path) -> None:
    listing_ids = seed_data_folder(tmp_path)
    title = 'Listing <1> "quoted"'
    with closing(storage.open_database(tmp_path / DATABASE_FILE_NAME)) as connection:
        connection.execute("UPDATE listings SET title = ? WHERE listing_id = ?", (title, listing_ids[0]))
        connection.commit()
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text

    assert title not in page
    assert 'rel="noopener noreferrer">Listing &lt;1&gt; &#34;quoted&#34;</a>' in page


def test_a_tracker_without_kept_listings_shows_no_section(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)  # facts stored under DEFAULT_TRACKER_MODEL: none read under another model
    services, _ = build_services(tmp_path)
    services.tracker_model = "openai:another-model"

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text

    assert "<h2 class=\"prices-heading\">Test tracker</h2>" in page
    assert "0 listings · 0 excluded · 5 not read yet" in page
    assert "prices-chip" not in page
    assert "prices-section" not in page


def test_the_facts_are_read_under_the_tracker_model(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)  # facts stored under DEFAULT_TRACKER_MODEL
    services, _ = build_services(tmp_path)
    services.tracker_model = "openai:another-model"

    with open_client(services) as client:
        page = client.get("/prices/test-tracker").text

    assert "0 listings · 0 excluded · 5 not read yet" in page


def test_an_unknown_tracker_name_is_404(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/no-such-tracker")

    assert response.status_code == 404
    assert "No price tracker has that name." in response.text


def test_an_empty_trackers_folder_gives_an_empty_list(tmp_path: Path) -> None:
    (tmp_path / "trackers").mkdir()
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices")

    assert response.status_code == 200
    assert "No price trackers yet." in response.text


def test_without_a_data_folder_the_list_is_empty_and_a_name_is_404() -> None:
    services, _ = build_services(None)

    with open_client(services) as client:
        assert "No price trackers yet." in client.get("/prices").text
        assert client.get("/prices/test-tracker").status_code == 404


def test_a_failing_loader_shows_a_calm_message(tmp_path: Path) -> None:
    (tmp_path / "trackers").mkdir()
    (tmp_path / "trackers" / "test-tracker.json").write_text(json.dumps(SPEC_VALUES), encoding="utf-8")
    (tmp_path / DATABASE_FILE_NAME).mkdir()  # a folder where the database file should be: opening it fails
    services, _ = build_services(tmp_path)

    with open_client(services) as client:
        response = client.get("/prices/test-tracker")

    assert response.status_code == 500
    assert "Something went wrong" in response.text
    assert "Traceback" not in response.text


def test_a_price_page_is_answered_while_the_turn_is_held(tmp_path: Path) -> None:
    seed_data_folder(tmp_path)
    services, _ = build_services(tmp_path)
    asyncio.run(services.turn.acquire())  # as an Ask run holds it
    responses: list[int] = []

    with open_client(services) as client:
        request_thread = threading.Thread(target=lambda: responses.append(client.get("/prices").status_code))
        request_thread.start()
        request_thread.join(timeout=10)

    assert services.turn.locked()
    assert responses == [200]


# --- view models (pure) -------------------------------------------------------------------------------------------


def test_month_label() -> None:
    assert month_label("2029-01") == "Jan 2029"
    assert month_label("unknown") == "unknown"
    assert month_label("A") == "A"


def test_field_heading_reads_as_words() -> None:
    assert field_heading("expiry_month") == "expiry month"
    assert field_heading("variant") == "variant"


def test_format_updated_is_singapore_time() -> None:
    assert format_updated(NOW) == "1 Dec 10:05"
    assert format_updated(None) == "-"


def test_whole_dollars() -> None:
    assert whole_dollars(4250.4) == "S$4,250"
    assert whole_dollars(None) == "-"


def page_view(spec: TrackerSpec, items: list[TrackedListing], section_key: str | None = None) -> TrackerPageView:
    return tracker_page_view(price_range_report(spec, items, NOW), NOW, section_key)


def shown_view(spec: TrackerSpec, items: list[TrackedListing]) -> SectionView:
    section = page_view(spec, items).section
    assert section is not None
    return section


THREE_SECTIONS = [
    tracked("1", 100.0, variant="A"),
    tracked("2", 200.0, variant="A&B"),
    tracked("3", 300.0, variant="A&B"),
    tracked("4", 400.0, variant="B"),
    tracked("5", 500.0, variant="B"),
]


def test_section_chips_link_each_section_and_select_the_largest_by_default() -> None:
    view = page_view(SPEC, THREE_SECTIONS)

    assert view.counts == [
        CountPart("5 listings", ""),
        CountPart("0 excluded", ""),
        CountPart("updated 1 Dec 10:05", ""),
    ]
    assert [(chip.label, chip.count, chip.url, chip.selected) for chip in view.chips] == [
        ("A", 1, "/prices/test-tracker?section=A", False),
        ("A&B", 2, "/prices/test-tracker?section=A%26B", True),  # the first of the two largest
        ("B", 2, "/prices/test-tracker?section=B", False),
    ]
    assert view.section is not None and view.section.label == "A&B"


def test_a_section_key_picks_its_section_and_chip() -> None:
    view = page_view(SPEC, THREE_SECTIONS, "B")

    assert [chip.selected for chip in view.chips] == [False, False, True]
    assert view.section is not None and view.section.summary == "2 · S$400 to S$500"


def test_an_unknown_section_key_falls_back_to_the_largest_section() -> None:
    view = page_view(SPEC, THREE_SECTIONS, "nope")

    assert view.section is not None and view.section.label == "A&B"


def test_one_section_has_no_chips_and_no_section_has_no_view() -> None:
    assert page_view(SPEC, [tracked("1", 100.0)]).chips == []
    view = page_view(SPEC, [])
    assert (view.chips, view.section) == ([], None)


def test_bar_groups_are_years_with_unknown_last() -> None:
    section = shown_view(
        SPEC,
        [
            tracked("1", 4000.0, expiry="2029-01-15"),
            tracked("2", 6000.0, expiry="2029-06-01"),
            tracked("3", 8000.0, expiry="2029-06-20"),
            tracked("4", 3000.0, expiry="2030-02-01"),
            tracked("5", 5000.0, expiry=None),
        ],
    )

    assert section.column == "expiry"
    assert [tick.label for tick in section.ticks] == ["3k", "4k", "5k", "6k", "7k", "8k"]
    assert [(bar.label, bar.href, bar.count) for bar in section.bars] == [
        ("2029", "#group-2029", 3),
        ("2030", "#group-2030", 1),
        ("unknown", "#group-unknown", 1),
    ]
    first_bar = section.bars[0]
    assert (first_bar.range, first_bar.median) == ("S$4,000 to S$8,000", "S$6,000")
    assert first_bar.bar == RangeBar(left=20, right=100, median=60)


def test_bar_text_for_one_price_and_no_median_below_three_prices() -> None:
    section = shown_view(
        SPEC,
        [
            tracked("1", 100.0, expiry="2029-01-15"),
            tracked("2", 200.0, expiry="2030-01-15"),
            tracked("3", 300.0, expiry="2030-02-15"),
        ],
    )

    assert [(bar.range, bar.median, bar.bar.median) for bar in section.bars] == [
        ("S$100", "", None),
        ("S$200 to S$300", "", None),
    ]


def test_posts_follow_the_groups_with_the_anchor_on_each_first_post() -> None:
    section = shown_view(
        SPEC,
        [
            tracked("1", 300.0, expiry="2029-06-01"),
            tracked("2", 100.0, expiry="2029-01-15"),
            tracked("3", 200.0, expiry="2029-01-20"),
            tracked("4", 400.0, expiry=None),
        ],
    )

    assert [(post.anchor, post.when, post.months, post.price, post.title) for post in section.posts] == [
        ("group-2029", "Jan 2029", "25 mo", "S$100", "Listing 2"),
        ("", "Jan 2029", "25 mo", "S$200", "Listing 3"),
        ("", "Jun 2029", "30 mo", "S$300", "Listing 1"),
        ("group-unknown", "unknown", "", "S$400", "Listing 4"),
    ]
    assert section.posts[0].url == "https://www.carousell.sg/p/2/"


def test_one_field_grouping_has_one_all_bar_and_posts_without_a_month() -> None:
    spec = TrackerSpec.model_validate({**SPEC_VALUES, "group_by": ["variant"]})

    section = shown_view(spec, [tracked("1", 100.0), tracked("2", 200.0)])

    assert section.column == ""
    assert [(bar.label, bar.href, bar.count, bar.range) for bar in section.bars] == [
        ("all", "#group-all", 2, "S$100 to S$200")
    ]
    assert [(post.anchor, post.when, post.months) for post in section.posts] == [("group-all", "", ""), ("", "", "")]


def test_the_excluded_part_links_only_when_listings_were_excluded() -> None:
    with_excluded = price_range_report(SPEC, [tracked("1", 100.0), tracked("2", 200.0, kind="part")], NOW)
    without = price_range_report(SPEC, [tracked("1", 100.0)], NOW)

    assert count_parts(with_excluded, None, "/excluded-page")[1] == CountPart("1 excluded", "/excluded-page")
    assert count_parts(without, None, "/excluded-page")[1] == CountPart("0 excluded", "")


def test_a_three_field_report_gives_the_index_of_its_first_field() -> None:
    items = [
        tracked("1", 100.0, item="x"),
        tracked("2", 200.0, item="X "),
        tracked("3", 300.0, item="x"),
        tracked("4", 400.0, item="a&b"),
        tracked("5", 500.0, item="A&B"),
        tracked("6", 600.0, item="y"),
        *[tracked(f"u{number}", 700.0, item=None) for number in range(4)],
    ]

    view = page_view(THREE_FIELD_SPEC, items)

    assert view.chips == []
    assert view.counts[1].url == ""
    section = view.section
    assert section is not None
    assert (section.label, section.summary, section.column, section.posts) == ("", "", "item", [])
    assert [(bar.label, bar.count, bar.href) for bar in section.bars] == [
        ("X", 3, "/prices/sweep-tracker?group=X"),
        ("A&B", 2, "/prices/sweep-tracker?group=A%26B"),
        ("Y", 1, "/prices/sweep-tracker?group=Y"),
        ("unknown", 4, "/prices/sweep-tracker?group=unknown"),
    ]
    assert [tick.label for tick in section.ticks] == ["0", "200", "400", "600", "800"]  # one scale for every bar
    assert (section.bars[0].bar.left, section.bars[-1].bar.left) == (12.5, 87.5)


def test_a_three_field_report_without_listings_has_no_index() -> None:
    assert page_view(THREE_FIELD_SPEC, []).section is None


def test_with_a_group_key_the_chips_and_the_excluded_link_keep_the_group() -> None:
    items = [*THREE_SECTIONS, tracked("9", 100.0, kind="part")]
    view = tracker_page_view(price_range_report(SPEC, items, NOW), NOW, None, "A&B")

    assert view.chips[0].url == "/prices/test-tracker?group=A%26B&section=A"
    assert view.counts[1] == CountPart("1 excluded", "/prices/test-tracker/excluded?group=A%26B")


def test_one_far_price_does_not_flatten_the_other_bars() -> None:
    section = shown_view(
        SPEC,
        [
            tracked("1", 100.0, expiry="2029-01-15"),
            tracked("2", 200.0, expiry="2029-02-15"),
            tracked("3", 300.0, expiry="2030-01-15"),
            tracked("4", 400.0, expiry="2030-02-15"),
            tracked("5", 999999.0, expiry="2031-01-15"),
        ],
    )

    first, second, far = (bar.bar for bar in section.bars)
    assert first.right < second.left
    assert far.left == far.right == 100
    assert section.summary == "5 · S$100 to S$999,999"


def test_excluded_page_rows_read_the_keep_value_as_words() -> None:
    spec = TrackerSpec.model_validate(
        {
            **SPEC_VALUES,
            "fields": [
                {"name": "kind", "type": "enum", "enum_values": ["whole", "several_units"], "hint": "What it offers."},
                *SPEC_VALUES["fields"][1:],
            ],
        }
    )
    items = [tracked("1", 100.0), tracked("2", 250.0, kind="several_units"), tracked("3", None, kind=None)]

    view = excluded_page_view(spec, excluded_listings(spec, items))

    assert view.count == 2
    assert [(row.reason, row.price, row.title, row.url) for row in view.rows] == [
        ("several units", "S$250", "Listing 2", "https://www.carousell.sg/p/2/"),
        ("unknown", "-", "Listing 3", "https://www.carousell.sg/p/3/"),
    ]


# --- Add and Refresh (pure) ---------------------------------------------------------------------------------------


def test_a_tracker_row_has_the_specs_name_and_url() -> None:
    row = tracker_row(price_range_report(SPEC, [], NOW), None)

    assert (row.name, row.url) == ("test-tracker", "/prices/test-tracker")


def test_new_title_problem() -> None:
    assert new_title_problem("Other item 2") is None
    assert [new_title_problem(title) for title in ("", "!!!", "a" * 61)] == [TITLE_PROBLEM_MESSAGE] * 3


def test_tracker_actions() -> None:
    assert tracker_actions(True, True, None) == TrackerActions(False, "")
    assert tracker_actions(True, True, "OPENAI_API_KEY") == TrackerActions(False, "")
    assert tracker_actions(False, False, None) == TrackerActions(False, ACTIONS_OFF_TEXT)
    assert tracker_actions(False, True, "OPENAI_API_KEY") == TrackerActions(
        False, "Add and Refresh need OPENAI_API_KEY in .env"
    )
    assert tracker_actions(False, True, None) == TrackerActions(True, "")


def job(**changes: Any) -> TrackerJob:
    values: dict[str, Any] = {"tracker_name": "test-tracker", "title": "Test tracker", "started_at": NOW}
    return TrackerJob(**(values | changes))


def test_shown_job_is_a_running_or_failed_job() -> None:
    failed = job(finished_at=NOW, error=ErrorMessage("No listings found. Nothing saved."))

    assert shown_job(None) is None
    assert shown_job(job(finished_at=NOW)) is None
    assert shown_job(job()).running and shown_job(job()).poll_url == "/prices/test-tracker/job"
    assert shown_job(failed).error == failed.error and not shown_job(failed).running


def test_job_status() -> None:
    assert job_status(job()) == "Waiting"
    assert job_status(job(stage=JobStage.DRAFTING)) == "Drafting fields"
    assert job_status(job(stage=JobStage.READING, pages_done=40, pages_total=130)) == "Reading 40 of 130"
    assert job_status(job(stage=JobStage.READING)) == "Reading"
