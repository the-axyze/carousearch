"""market.tracker_creation: harvesting a new tracker's search through FakeCarousell, and drafting its spec with a fake
drafter. A temporary SQLite database; no network, no model calls."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from carousearch import storage
from carousearch.agent.extraction import FieldSpec
from carousearch.carousell.errors import CarousellBlockedError
from carousearch.carousell.parse import parse_search_response
from carousearch.market.tracker_creation import (
    FIELDS_DID_NOT_FIT_TEXT,
    NO_LISTINGS_TEXT,
    TrackerCreationError,
    draft_tracker_spec,
    harvest_sample_titles,
)
from carousearch.market.tracker_drafting import new_search_request
from carousearch.market.tracker_spec import TrackerSpec

from fake_carousell import SEARCH_PATH, FakeCarousell
from fixture_files import load_json_fixture
from tracker_examples import TEMPLATE, blocked_response, drafted_fields, empty_search_response

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SEARCH = new_search_request(TEMPLATE, "Other item 2")


class FakeDrafter:
    """Answers with fixed fields and records what it was asked."""

    def __init__(self, fields: list[dict]) -> None:
        self.fields = [FieldSpec.model_validate(field) for field in fields]
        self.calls: list[tuple[TrackerSpec, str, list[str]]] = []

    async def draft_fields(self, template: TrackerSpec, title: str, listing_titles: Sequence[str]) -> list[FieldSpec]:
        self.calls.append((template, title, list(listing_titles)))
        return self.fields


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "test.db")
    yield database
    database.close()


def sample(carousell: FakeCarousell, connection, limit: int = 60) -> list[str]:
    return harvest_sample_titles(carousell.client(), connection, SEARCH, TEMPLATE.limits, lambda: NOW, limit)


def fixture_titles() -> list[str]:
    listings = parse_search_response(load_json_fixture("search_price_condition.json")).listings
    return [listing.title for listing in listings]


def test_the_sample_is_the_harvested_titles(connection) -> None:
    assert sample(FakeCarousell(), connection) == fixture_titles()


def test_the_sample_is_cut_to_the_limit(connection) -> None:
    assert sample(FakeCarousell(), connection, limit=2) == fixture_titles()[:2]


def test_the_search_sent_has_the_new_query_and_the_templates_filters(connection) -> None:
    carousell = FakeCarousell()

    sample(carousell, connection)

    first_search = next(request for request in carousell.api_requests if request.url.path == SEARCH_PATH)
    body = json.dumps(json.loads(first_search.content))
    assert "other item 2" in body and "100" in body


def test_no_listings_raises_a_creation_error(connection) -> None:
    with pytest.raises(TrackerCreationError, match=NO_LISTINGS_TEXT):
        sample(FakeCarousell(page_responses={None: empty_search_response()}), connection)


def test_a_blocked_search_raises(connection) -> None:
    carousell = FakeCarousell(api_responses=[blocked_response(), blocked_response()])  # the client re-bootstraps once

    with pytest.raises(CarousellBlockedError):
        sample(carousell, connection)


def draft(drafter: FakeDrafter) -> TrackerSpec:
    return asyncio.run(draft_tracker_spec(drafter, TEMPLATE, "other-item-2", "Other item 2", SEARCH, ["Listing 1"]))


def test_the_drafted_spec_is_the_new_tracker() -> None:
    drafter = FakeDrafter(drafted_fields())

    spec = draft(drafter)

    assert (spec.name, spec.title, spec.searches) == ("other-item-2", "Other item 2", [SEARCH])
    assert spec.fields[1].enum_values == ["C", "D"]
    assert drafter.calls == [(TEMPLATE, "Other item 2", ["Listing 1"])]


@pytest.mark.parametrize(
    "fields",
    [
        drafted_fields(kind={"name": "sort", "type": "enum", "enum_values": ["whole"], "hint": "Renamed."}),
        drafted_fields(kind={"name": "kind", "type": "enum", "enum_values": ["single"], "hint": "Lost a value."}),
    ],
    ids=["renamed", "keep value lost"],
)
def test_fields_that_do_not_fit_raise_a_creation_error(fields: list[dict]) -> None:
    with pytest.raises(TrackerCreationError, match=FIELDS_DID_NOT_FIT_TEXT):
        draft(FakeDrafter(fields))
