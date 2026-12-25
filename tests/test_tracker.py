"""refresh_tracker and load_tracked_listings: scripted searches and listing pages through FakeCarousell, a fake
extractor, a temporary SQLite database. No network, no model calls."""

import asyncio
import copy
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic_ai.exceptions import UnexpectedModelBehavior

from carousearch import storage
from carousearch.agent.extraction import FieldSpec
from carousearch.carousell.errors import CarousellBlockedError
from carousearch.market import tracker
from carousearch.market.facts import fields_key
from carousearch.market.listing_watch import ListingStatus
from carousearch.market.tracker import load_tracked_listings, refresh_tracker, tracker_updated_at
from carousearch.market.tracker_spec import TrackerSpec

from fake_carousell import FakeCarousell
from fixture_files import listing_cards, load_json_fixture
from tracker_examples import WATCHED_CATEGORY, blocked_response, seed_watched_listings

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DETAIL_PATH = re.compile(r"/listings/(\d+)/detail/")
BLOCK_ID = re.compile(r'<listing id="(\d+)">')

SPEC = TrackerSpec.model_validate(
    {
        "name": "test-tracker",
        "title": "Test tracker",
        "searches": [{"query": "test item"}],
        "limits": {"max_pages": 5},
        "fields": [
            {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers."},
            {"name": "variant", "type": "enum", "enum_values": ["A", "B"], "hint": "The variant stated."},
        ],
        "keep": {"field": "kind", "values": ["whole"]},
        "group_by": ["variant"],
    }
)
WATCHED_SPEC = TrackerSpec.model_validate(
    SPEC.model_dump(exclude={"searches"}) | {"watched_category": WATCHED_CATEGORY}
)


def search_page(listing_ids: list[str], next_page: str | None, prices: list[str] | None = None) -> httpx.Response:
    """The saved search fixture with its first cards rewritten to the given ids (and prices) and paging fields."""
    response_json = copy.deepcopy(load_json_fixture("search_price_condition.json"))
    cards = listing_cards(response_json)
    for index, card in enumerate(cards[: len(listing_ids)]):
        card["id"] = listing_ids[index]
        card["title"] = f"Listing {listing_ids[index]}"
        if prices is not None:
            card["price"] = prices[index]
    response_json["data"]["results"] = [
        item
        for item in response_json["data"]["results"]
        if "listingCard" not in item or item["listingCard"]["id"] in listing_ids
    ]
    response_json["data"]["hasMore"] = next_page is not None
    if next_page is not None:
        response_json["data"]["session"] = next_page
    return httpx.Response(200, json=response_json)


class TrackerCarousell(FakeCarousell):
    """FakeCarousell whose listing pages carry the requested id; some ids fail or are blocked."""

    def __init__(self, page_responses: dict[str | None, httpx.Response]) -> None:
        super().__init__(page_responses=page_responses)
        self.failing_ids: set[str] = set()
        self.blocked_ids: set[str] = set()

    @property
    def detail_requests(self) -> list[str]:
        return [DETAIL_PATH.search(request.url.path).group(1) for request in self.api_requests
                if DETAIL_PATH.search(request.url.path)]

    def handle(self, request: httpx.Request) -> httpx.Response:
        match = DETAIL_PATH.search(request.url.path)
        if match is None:
            return super().handle(request)
        self.requests.append(request)
        listing_id = match.group(1)
        if listing_id in self.blocked_ids:
            return blocked_response()
        if listing_id in self.failing_ids:
            return httpx.Response(500, text="server error")
        response_json = copy.deepcopy(load_json_fixture("listing_detail.json"))
        for screen in response_json["data"]["screens"]:
            default_value = screen.get("meta", {}).get("default_value")
            if isinstance(default_value, dict) and "id" in default_value:
                default_value["id"] = listing_id
                default_value["description"] = f"Description of {listing_id}"
        return httpx.Response(200, json=response_json)


class FakeExtractor:
    """Answers each listing from a fixed dict; listings missing from the dict are left out of the answer."""

    model_name = "test:fake-model"

    def __init__(self, answers: dict[str, dict[str, Any]], failing_calls: Sequence[int] = ()) -> None:
        self.answers = answers
        self.failing_calls = set(failing_calls)  # 1-based call numbers that raise
        self.calls: list[list[str]] = []

    async def extract_fields(self, specs: Sequence[FieldSpec], listing_blocks: Sequence[str]) -> list[dict[str, Any]]:
        listing_ids = [BLOCK_ID.search(block).group(1) for block in listing_blocks]
        self.calls.append(listing_ids)
        if len(self.calls) in self.failing_calls:
            raise UnexpectedModelBehavior("scripted failure")
        return [{"listing_id": listing_id, **self.answers[listing_id]} for listing_id in listing_ids
                if listing_id in self.answers]


def all_whole(listing_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    return {listing_id: {"kind": "whole", "variant": "A"} for listing_id in listing_ids}


def two_pages() -> dict[str | None, httpx.Response]:
    return {None: search_page(["1", "2", "3", "4", "5"], "page-2"), "page-2": search_page(["6", "7", "8"], None)}


def refresh(carousell, connection, extractor, spec=SPEC, clock_time=NOW, reuse_within=None, progress=None):
    return asyncio.run(
        refresh_tracker(carousell.client(), connection, spec, extractor, lambda: clock_time, reuse_within, progress)
    )


def stored_facts(connection, extractor) -> dict[str, dict[str, Any]]:
    key = fields_key(SPEC.fields, extractor.model_name)
    loaded = storage.load_listing_facts(connection, key, [str(number) for number in range(1, 20)])
    return {listing_id: facts.facts for listing_id, facts in loaded.items()}


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "test.db")
    yield database
    database.close()


def test_first_refresh_reads_every_listing(connection) -> None:
    carousell = TrackerCarousell(two_pages())
    extractor = FakeExtractor(all_whole(["1", "2", "3", "4", "5", "6", "7"]))  # "8" is left out by the model

    result = refresh(carousell, connection, extractor)

    assert result.listing_ids == ["1", "2", "3", "4", "5", "6", "7", "8"]
    assert result.details_fetched == 8
    assert result.facts_saved == 7
    assert result.failed_listing_ids == ["8"] and result.waiting_listing_ids == []
    facts = stored_facts(connection, extractor)
    assert facts["1"] == {"kind": "whole", "variant": "A"}
    assert "8" not in facts


def test_a_listing_left_out_by_the_model_is_read_again_next_time(connection) -> None:
    first_extractor = FakeExtractor(all_whole(["1", "2", "3"]))
    refresh(TrackerCarousell({None: search_page(["1", "2", "3", "4"], None)}), connection, first_extractor)
    second_extractor = FakeExtractor(all_whole(["4"]))

    result = refresh(TrackerCarousell({None: search_page(["1", "2", "3", "4"], None)}), connection, second_extractor,
                     clock_time=NOW + timedelta(hours=1))

    assert second_extractor.calls == [["4"]]
    assert result.facts_saved == 1
    assert result.failed_listing_ids == []


def test_a_listing_answered_with_every_field_null_is_saved(connection) -> None:
    extractor = FakeExtractor({"1": {"kind": None, "variant": None}})

    result = refresh(TrackerCarousell({None: search_page(["1"], None)}), connection, extractor)

    assert result.facts_saved == 1
    assert stored_facts(connection, extractor)["1"] == {"kind": None, "variant": None}


def test_second_refresh_reads_nothing_and_requests_no_page(connection) -> None:
    extractor = FakeExtractor(all_whole(["1", "2", "3", "4", "5", "6", "7", "8"]))
    refresh(TrackerCarousell(two_pages()), connection, extractor)
    second_carousell = TrackerCarousell(two_pages())

    result = refresh(second_carousell, connection, extractor, clock_time=NOW + timedelta(hours=1))

    assert result.details_fetched == 0
    assert result.facts_saved == 0
    assert second_carousell.detail_requests == []
    assert len(extractor.calls) == 1


def test_a_listing_whose_price_changed_is_read_again(connection) -> None:
    extractor = FakeExtractor(all_whole(["1", "2", "3"]))
    refresh(TrackerCarousell({None: search_page(["1", "2", "3"], None, ["S$100", "S$200", "S$300"])}),
            connection, extractor)
    later_carousell = TrackerCarousell({None: search_page(["1", "2", "3"], None, ["S$100", "S$150", "S$300"])})

    result = refresh(later_carousell, connection, extractor, clock_time=NOW + timedelta(days=1))

    assert later_carousell.detail_requests == ["2"]
    assert result.facts_saved == 1
    assert extractor.calls[-1] == ["2"]


def test_max_new_details_leaves_the_rest_waiting(connection) -> None:
    spec = SPEC.model_copy(update={"max_new_details": 3})
    carousell = TrackerCarousell(two_pages())

    result = refresh(carousell, connection, FakeExtractor(all_whole(["1", "2", "3"])), spec=spec)

    assert carousell.detail_requests == ["1", "2", "3"]
    assert result.facts_saved == 3
    assert result.waiting_listing_ids == ["4", "5", "6", "7", "8"]


def test_a_blocked_page_raises_at_once(connection) -> None:
    carousell = TrackerCarousell(two_pages())
    carousell.blocked_ids = {"2"}
    extractor = FakeExtractor({})

    with pytest.raises(CarousellBlockedError):
        refresh(carousell, connection, extractor)

    assert "3" not in carousell.detail_requests
    assert extractor.calls == []


def test_three_failed_pages_stop_the_fetching(connection) -> None:
    carousell = TrackerCarousell(two_pages())
    carousell.failing_ids = {"2", "3", "5"}

    result = refresh(carousell, connection, FakeExtractor(all_whole(["1", "4"])))

    assert carousell.detail_requests == ["1", "2", "3", "4", "5"]
    assert result.failed_listing_ids == ["2", "3", "5"]
    assert result.waiting_listing_ids == ["6", "7", "8"]
    assert result.facts_saved == 2


def test_a_failed_model_batch_does_not_lose_the_other_batch(connection, monkeypatch) -> None:
    monkeypatch.setattr(tracker, "LISTINGS_PER_MODEL_CALL", 5)
    extractor = FakeExtractor(all_whole(["1", "2", "3", "4", "5", "6", "7", "8"]), failing_calls=[1])

    result = refresh(TrackerCarousell(two_pages()), connection, extractor)

    assert result.failed_listing_ids == ["1", "2", "3", "4", "5"]
    assert result.facts_saved == 3
    assert set(stored_facts(connection, extractor)) == {"6", "7", "8"}


def test_load_tracked_listings_pairs_rows_with_facts_or_none(connection) -> None:
    spec = SPEC.model_copy(update={"max_new_details": 2})
    extractor = FakeExtractor(all_whole(["1", "2"]))
    refresh(TrackerCarousell({None: search_page(["1", "2", "3"], None)}), connection, extractor, spec=spec)

    tracked = load_tracked_listings(connection, spec, fields_key(spec.fields, extractor.model_name))

    assert [item.row.listing_id for item in tracked] == ["1", "2", "3"]
    assert [item.facts for item in tracked] == [{"kind": "whole", "variant": "A"}] * 2 + [None]


def test_load_tracked_listings_without_a_harvest_is_empty(connection) -> None:
    assert load_tracked_listings(connection, SPEC, "any-key") == []


# --- progress -----------------------------------------------------------------------------------------------------


def test_progress_is_called_before_each_listing_page(connection) -> None:
    calls: list[tuple[int, int]] = []

    refresh(TrackerCarousell(two_pages()), connection, FakeExtractor(all_whole(["1"])),
            progress=lambda done, total: calls.append((done, total)))

    assert calls == [(index, 8) for index in range(8)]


def test_progress_counts_only_the_listings_read_this_time(connection) -> None:
    calls: list[tuple[int, int]] = []
    spec = SPEC.model_copy(update={"max_new_details": 3})

    refresh(TrackerCarousell(two_pages()), connection, FakeExtractor({}), spec=spec,
            progress=lambda done, total: calls.append((done, total)))

    assert calls == [(0, 3), (1, 3), (2, 3)]


def test_an_error_raised_by_progress_stops_the_refresh(connection) -> None:
    carousell = TrackerCarousell(two_pages())
    extractor = FakeExtractor(all_whole(["1", "2", "3"]))

    def stop_on_third_call(done: int, total: int) -> None:
        if done == 2:
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        refresh(carousell, connection, extractor, progress=stop_on_third_call)

    assert len(carousell.detail_requests) == 2
    assert stored_facts(connection, extractor) == {}


# --- a watched category -------------------------------------------------------------------------------------------


def refresh_watched(connection, extractor, clock_time=NOW, spec=WATCHED_SPEC, progress=None):
    """A refresh of the watched tracker; it must not make a Carousell request."""
    carousell = FakeCarousell()
    result = refresh(carousell, connection, extractor, spec=spec, clock_time=clock_time, progress=progress)
    assert carousell.requests == []
    return result


def test_a_watched_refresh_reads_every_open_listing_from_its_stored_page(connection) -> None:
    long_ago = NOW - timedelta(days=60)
    seed_watched_listings(connection, ["2", "1", "3"], long_ago)
    extractor = FakeExtractor(all_whole(["1", "2", "3"]))

    result = refresh_watched(connection, extractor)

    assert result.run_ids == [] and result.details_fetched == 0
    assert result.listing_ids == ["1", "2", "3"]
    assert extractor.calls == [["1", "2", "3"]]
    assert result.facts_saved == 3
    assert result.failed_listing_ids == [] and result.waiting_listing_ids == []
    assert set(stored_facts(connection, extractor)) == {"1", "2", "3"}


def test_only_open_listings_are_read_and_loaded(connection) -> None:
    seed_watched_listings(connection, ["1"], NOW)
    seed_watched_listings(connection, ["2"], NOW, ListingStatus.SOLD)
    seed_watched_listings(connection, ["3"], NOW, ListingStatus.RESERVED)
    extractor = FakeExtractor(all_whole(["1", "2", "3"]))

    refresh_watched(connection, extractor)
    tracked = load_tracked_listings(connection, WATCHED_SPEC, fields_key(WATCHED_SPEC.fields, extractor.model_name))

    assert extractor.calls == [["1"]]
    assert [(item.row.listing_id, item.facts) for item in tracked] == [("1", {"kind": "whole", "variant": "A"})]


def test_a_second_watched_refresh_reads_nothing(connection) -> None:
    seed_watched_listings(connection, ["1", "2"], NOW)
    extractor = FakeExtractor(all_whole(["1", "2"]))
    refresh_watched(connection, extractor)

    result = refresh_watched(connection, extractor, clock_time=NOW + timedelta(days=1))

    assert result.facts_saved == 0
    assert len(extractor.calls) == 1


def test_a_watched_listing_with_a_newer_version_is_read_again(connection) -> None:
    seed_watched_listings(connection, ["1", "2"], NOW)
    extractor = FakeExtractor(all_whole(["1", "2"]))
    refresh_watched(connection, extractor)
    seed_watched_listings(connection, ["2"], NOW + timedelta(days=1), price=90.0)

    refresh_watched(connection, extractor, clock_time=NOW + timedelta(days=2))

    assert extractor.calls == [["1", "2"], ["2"]]


def test_a_watched_listing_without_a_stored_page_or_row_is_failed(connection) -> None:
    seed_watched_listings(connection, ["1", "2", "3"], NOW)
    connection.execute("DELETE FROM listing_detail_cache WHERE listing_id = '2'")
    connection.execute("DELETE FROM listings WHERE listing_id = '3'")
    extractor = FakeExtractor(all_whole(["1", "2", "3"]))

    result = refresh_watched(connection, extractor)

    assert result.failed_listing_ids == ["2", "3"]
    assert extractor.calls == [["1"]]


def test_a_watched_refresh_ignores_max_new_details(connection) -> None:
    seed_watched_listings(connection, ["1", "2", "3"], NOW)
    spec = WATCHED_SPEC.model_copy(update={"max_new_details": 1})

    result = refresh_watched(connection, FakeExtractor(all_whole(["1", "2", "3"])), spec=spec)

    assert result.facts_saved == 3 and result.waiting_listing_ids == []


def test_progress_is_called_once_per_watched_listing_read(connection) -> None:
    seed_watched_listings(connection, ["1", "2"], NOW)
    calls: list[tuple[int, int]] = []

    refresh_watched(connection, FakeExtractor(all_whole(["1", "2"])),
                    progress=lambda done, total: calls.append((done, total)))

    assert calls == [(0, 2), (1, 2)]


# --- tracker_updated_at -------------------------------------------------------------------------------------------


def test_a_search_tracker_was_updated_when_its_harvest_finished(connection) -> None:
    refresh(TrackerCarousell({None: search_page(["1"], None)}), connection, FakeExtractor(all_whole(["1"])))

    assert tracker_updated_at(connection, SPEC) == NOW


def test_a_watched_tracker_was_updated_when_its_category_was_last_checked(connection) -> None:
    seed_watched_listings(connection, ["1"], NOW)
    seed_watched_listings(connection, ["2"], NOW + timedelta(hours=1), ListingStatus.SOLD)

    assert tracker_updated_at(connection, WATCHED_SPEC) == NOW + timedelta(hours=1)


def test_a_tracker_with_nothing_collected_has_no_updated_time(connection) -> None:
    assert tracker_updated_at(connection, SPEC) is None
    assert tracker_updated_at(connection, WATCHED_SPEC) is None
