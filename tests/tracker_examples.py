"""Shared price tracker test data: a neutral template spec and the fields a model would draft from it."""

from typing import Any

from carousearch.market.tracker_spec import TrackerSpec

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
