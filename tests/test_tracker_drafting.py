"""Unit tests for market.tracker_drafting: the new search, the prompt, and the checks and merge of drafted fields."""

import pytest
from pydantic import ValidationError

from carousearch.agent.extraction import FieldSpec
from carousearch.market.tracker_drafting import (
    FieldDraftError,
    adapted_fields,
    build_field_draft_prompt,
    new_search_request,
    new_tracker_spec,
    query_for,
)
from carousearch.market.tracker_spec import TrackerSpec

from tracker_examples import TEMPLATE, TEMPLATE_VALUES, drafted_fields


def field_specs(values: list[dict]) -> list[FieldSpec]:
    return [FieldSpec.model_validate(field) for field in values]


def test_the_new_search_is_the_templates_first_with_the_title_as_query() -> None:
    search = new_search_request(TEMPLATE, "Other Item 2")

    assert query_for("  Other  Item 2 ") == "other item 2"
    assert search.query == "other item 2" and search.price_min == 100
    assert TEMPLATE.searches[0].query == "test item"


def test_adapted_fields_take_the_drafted_hints_and_values() -> None:
    fields = adapted_fields(TEMPLATE, field_specs(drafted_fields()))

    assert [(field.name, field.type) for field in fields] == [("kind", "enum"), ("variant", "enum"), ("expiry", "date")]
    assert fields[1].enum_values == ["C", "D"]
    assert [field.hint for field in fields] == [field["hint"] for field in drafted_fields()]


def test_a_drafted_unit_or_pattern_is_replaced_by_the_templates() -> None:
    drafted = drafted_fields(expiry={"name": "expiry", "type": "date", "hint": "Drafted.", "unit": "days",
                                     "pattern": r"(\d+)"})

    expiry = adapted_fields(TEMPLATE, field_specs(drafted))[2]

    assert expiry.unit is None and expiry.pattern is None


def test_a_non_enum_field_keeps_no_allowed_values() -> None:
    drafted = drafted_fields(expiry={"name": "expiry", "type": "date", "hint": "Drafted.", "enum_values": ["x"]})

    assert adapted_fields(TEMPLATE, field_specs(drafted))[2].enum_values is None


def without_whole() -> dict:
    return {"name": "kind", "type": "enum", "enum_values": ["single", "part"], "hint": "Drafted."}


@pytest.mark.parametrize(
    "drafted",
    [
        drafted_fields(kind={"name": "sort", "type": "enum", "enum_values": ["whole"], "hint": "Renamed."}),
        drafted_fields(expiry={"name": "expiry", "type": "str", "hint": "Retyped."}),
        [drafted_fields()[1], drafted_fields()[0], drafted_fields()[2]],
        drafted_fields()[:2],
        [*drafted_fields(), {"name": "extra", "type": "str", "hint": "One more."}],
        drafted_fields(kind=without_whole()),
    ],
    ids=["renamed", "retyped", "swapped", "missing", "extra", "keep value lost"],
)
def test_a_draft_that_does_not_fit_raises(drafted: list[dict]) -> None:
    with pytest.raises(FieldDraftError):
        adapted_fields(TEMPLATE, field_specs(drafted))


def test_an_enum_field_drafted_without_values_is_invalid() -> None:
    drafted = field_specs(drafted_fields())
    drafted[1] = FieldSpec.model_construct(name="variant", type="enum", enum_values=[], hint="No values.")

    with pytest.raises(ValidationError):
        adapted_fields(TEMPLATE, drafted)


def test_the_new_spec_copies_the_template_but_its_name_title_search_and_fields() -> None:
    search = new_search_request(TEMPLATE, "Other item 2")
    fields = adapted_fields(TEMPLATE, field_specs(drafted_fields()))

    spec = new_tracker_spec(TEMPLATE, "other-item-2", "Other item 2", search, fields)

    assert (spec.name, spec.title, spec.searches, spec.fields) == ("other-item-2", "Other item 2", [search], fields)
    assert (spec.limits, spec.keep, spec.group_by) == (TEMPLATE.limits, TEMPLATE.keep, TEMPLATE.group_by)
    assert spec.max_new_details == TEMPLATE.max_new_details


def test_a_template_with_two_searches_gives_a_spec_with_one() -> None:
    template = TrackerSpec.model_validate(TEMPLATE_VALUES | {"searches": [{"query": "test item"}, {"query": "other"}]})
    search = new_search_request(template, "Other item 2")

    spec = new_tracker_spec(template, "other-item-2", "Other item 2", search, template.fields)

    assert [request.query for request in spec.searches] == ["other item 2"]


def test_the_prompt_carries_the_template_the_new_title_and_the_listing_titles() -> None:
    prompt = build_field_draft_prompt(TEMPLATE, "Other item 2", ["Listing 1", "Listing 2"])

    assert "Template tracker: Test tracker" in prompt
    assert all(field.name in prompt and field.hint in prompt for field in TEMPLATE.fields)
    assert "Keep field: kind; keep values: whole" in prompt
    assert "New tracker: Other item 2" in prompt
    assert "<listing_titles>\n- Listing 1\n- Listing 2\n</listing_titles>" in prompt


def test_the_prompt_has_no_keep_line_without_a_keep_rule() -> None:
    template = TrackerSpec.model_validate(TEMPLATE_VALUES | {"keep": None})

    assert "Keep field" not in build_field_draft_prompt(template, "Other item 2", ["Listing 1"])
