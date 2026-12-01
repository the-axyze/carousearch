"""Shared price tracker test data: a neutral template spec, the fields a model would draft from it, and Carousell
answers for the fakes."""

import copy
from typing import Any

import httpx

from carousearch.market.tracker_spec import TrackerSpec

from fixture_files import load_json_fixture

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
