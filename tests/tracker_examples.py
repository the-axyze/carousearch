"""Shared price tracker test data: a neutral template spec, the fields a model would draft from it, Carousell
answers for the fakes, a scripted tracker model and the web services a tracker job runs with."""

import copy
import json
import re
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic_ai import models
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from carousearch import storage
from carousearch.carousell.parse import parse_listing_detail_response, parse_search_response
from carousearch.market.listing_watch import ListingStatus, WatchedListing, observe_listing
from carousearch.market.tracker_spec import TrackerSpec
from carousearch.screening.pipeline import ScreeningServices
from carousearch.web.services import WebServices

from fake_carousell import FakeCarousell
from fixture_files import load_json_fixture
from scripted_worker import user_content

models.ALLOW_MODEL_REQUESTS = False

NOW = datetime(2026, 12, 1, 2, 5, tzinfo=UTC)
LISTING_ID = re.compile(r'<listing id="([^"]+)">')

TEMPLATE_VALUES: dict[str, Any] = {  # tests/test_web_prices.py's SPEC_VALUES, with a price_min on its search
    "name": "test-tracker",
    "title": "Test tracker",
    "searches": [{"query": "test item", "price_min": 100}],
    "fields": [
        {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers."},
        {"name": "variant", "type": "enum", "enum_values": ["A", "B"], "hint": "The variant stated."},
        {"name": "expiry", "type": "date", "hint": "The expiry date stated."},
    ],
    "keep": {"field": "kind", "values": ["whole"]},
    "group_by": ["variant", "expiry"],
}
TEMPLATE = TrackerSpec.model_validate(TEMPLATE_VALUES)
WATCHED_CATEGORY = "1234"


def drafted_fields(**changes: dict[str, Any]) -> list[dict[str, Any]]:
    """The template's fields as the model would return them for "Other item 2": variant values C and D, new hints;
    `changes` replaces whole fields by name (e.g. kind={...} to break the draft)."""
    fields = [
        {"name": "kind", "type": "enum", "enum_values": ["whole", "part"], "hint": "What the post offers, drafted."},
        {"name": "variant", "type": "enum", "enum_values": ["C", "D"], "hint": "The variant stated, C or D."},
        {"name": "expiry", "type": "date", "hint": "The expiry date stated, drafted."},
    ]
    return [changes.get(field["name"], field) for field in fields]


def empty_search_response() -> httpx.Response:
    """The saved search fixture with no results and no next page."""
    response_json = copy.deepcopy(load_json_fixture("search_price_condition.json"))
    response_json["data"]["results"] = []
    response_json["data"]["hasMore"] = False
    return httpx.Response(200, json=response_json)


def blocked_response() -> httpx.Response:
    challenge = load_json_fixture("cloudflare_challenge.json")
    return httpx.Response(challenge["status_code"], headers=challenge["headers"], text=challenge["body"])


class TrackerModel:
    """Answers the field draft ("fields") with `drafted` and every extraction batch ("extracted") with `facts` for
    each listing id in the prompt; `fail_draft` raises UnexpectedModelBehavior instead of drafting."""

    def __init__(self, drafted: list[dict[str, Any]], facts: dict[str, Any], fail_draft: bool = False) -> None:
        self.drafted = drafted
        self.facts = facts
        self.fail_draft = fail_draft
        self.calls: list[str] = []  # the output tool of each call

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        output_tool = info.output_tools[0].name
        self.calls.append(output_tool)
        if output_tool == "fields":
            if self.fail_draft:
                raise UnexpectedModelBehavior("scripted failure")
            return ModelResponse(parts=[ToolCallPart(output_tool, {"fields": self.drafted})])
        listing_ids = LISTING_ID.findall(user_content(messages)[0])
        rows = [{"listing_id": listing_id, **self.facts} for listing_id in listing_ids]
        return ModelResponse(parts=[ToolCallPart(output_tool, {"rows": rows})])


class FixedClock:
    def __call__(self) -> datetime:
        return NOW


def tracker_services(data_dir: Path, carousell: FakeCarousell, model: TrackerModel, **changes: Any) -> WebServices:
    """The web services a tracker job runs with: the fake's client, a fixed clock and the scripted tracker model."""
    client = carousell.client()
    screening = ScreeningServices(client=client, store=None, resolver=None, clock=FixedClock())
    values: dict[str, Any] = {
        "carousell": client,
        "screening": screening,
        "price_lookup_enabled": False,
        "data_dir": data_dir,
        "tracker_language_model": FunctionModel(model),
    }
    return WebServices(**(values | changes))


def seed_template(data_dir: Path) -> None:
    """Only the template's spec file: every harvest goes through the fake."""
    (data_dir / "trackers").mkdir(parents=True)
    (data_dir / "trackers" / "test-tracker.json").write_text(json.dumps(TEMPLATE_VALUES), encoding="utf-8")


def seed_watched_listings(
    connection: sqlite3.Connection,
    listing_ids: Sequence[str],
    checked_at: datetime,
    status: ListingStatus = ListingStatus.OPEN,
    price: float = 100.0,
) -> None:
    """What a scrape of WATCHED_CATEGORY stores for each listing: its card, its page, a version and its watch row."""
    card = parse_search_response(load_json_fixture("search_price_condition.json")).listings[0]
    page = parse_listing_detail_response(load_json_fixture("listing_detail.json"))
    for listing_id in listing_ids:
        changes = {"id": listing_id, "title": f"Listing {listing_id}", "price": price}
        detail = page.model_copy(update={**changes, "description": f"Description of {listing_id}"})
        observation = observe_listing(WATCHED_CATEGORY, detail, in_search=True)
        storage.upsert_listings(connection, [card.model_copy(update=changes)], checked_at)
        storage.cache_listing_detail(connection, detail, checked_at)
        with connection:
            storage.add_listing_version(connection, observation, detail, checked_at)
            storage.save_watched_listing(
                connection,
                WatchedListing(WATCHED_CATEGORY, listing_id, status, price, observation.content_hash, checked_at,
                               checked_at),
            )
