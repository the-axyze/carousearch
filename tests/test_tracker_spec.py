"""Unit tests for market.tracker_spec: the TrackerSpec validators and reading spec files."""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from carousearch.market.tracker_spec import TrackerSpec, list_tracker_specs, load_tracker_spec

EXAMPLE_SPEC_PATH = Path(__file__).parent.parent / "docs" / "examples" / "price_tracker.example.json"


def spec_values(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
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
    values.update(overrides)
    return values


def write_spec(directory: Path, values: dict[str, Any]) -> Path:
    path = directory / f"{values['name']}.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_a_valid_spec_has_the_defaults():
    spec = TrackerSpec.model_validate(spec_values())

    assert spec.max_new_details == 150
    assert spec.limits.max_pages == 10
    assert [field.name for field in spec.fields] == ["kind", "variant", "expiry"]


def test_field_names_must_be_unique():
    fields = spec_values()["fields"] + [{"name": "variant", "type": "str", "hint": "Again."}]

    with pytest.raises(ValidationError, match="unique"):
        TrackerSpec.model_validate(spec_values(fields=fields))


def test_every_group_by_name_must_be_a_field():
    with pytest.raises(ValidationError, match="not a field"):
        TrackerSpec.model_validate(spec_values(group_by=["variant", "colour"]))


def test_keep_field_must_be_a_field():
    with pytest.raises(ValidationError, match="type enum"):
        TrackerSpec.model_validate(spec_values(keep={"field": "missing", "values": ["whole"]}))


def test_keep_field_must_be_an_enum():
    with pytest.raises(ValidationError, match="type enum"):
        TrackerSpec.model_validate(spec_values(keep={"field": "expiry", "values": ["2030-01-01"]}))


def test_keep_values_must_be_enum_values():
    with pytest.raises(ValidationError, match="enum_values"):
        TrackerSpec.model_validate(spec_values(keep={"field": "kind", "values": ["whole", "broken"]}))


def test_searches_must_not_have_a_page_cursor():
    with pytest.raises(ValidationError, match="page_cursor"):
        TrackerSpec.model_validate(spec_values(searches=[{"query": "test item", "page_cursor": "abc"}]))


def test_name_must_fit_a_file_name_and_a_url():
    with pytest.raises(ValidationError):
        TrackerSpec.model_validate(spec_values(name="Test Tracker"))


def test_unknown_keys_are_rejected():
    with pytest.raises(ValidationError):
        TrackerSpec.model_validate(spec_values(colour="red"))


def test_the_example_spec_loads():
    spec = load_tracker_spec(EXAMPLE_SPEC_PATH)

    assert [field.type for field in spec.fields] == ["enum", "enum", "date"]
    assert spec.keep is not None
    assert len(spec.group_by) == 2


def test_load_of_a_missing_file_raises_value_error(tmp_path):
    with pytest.raises(ValueError, match="could not read"):
        load_tracker_spec(tmp_path / "missing.json")


def test_list_of_a_missing_folder_is_empty(tmp_path):
    assert list_tracker_specs(tmp_path / "trackers") == []


def test_list_skips_an_invalid_file_with_a_warning(tmp_path, caplog):
    write_spec(tmp_path, spec_values(name="zeta"))
    write_spec(tmp_path, spec_values(name="alpha"))
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    write_spec(tmp_path, spec_values(name="bad-group", group_by=["colour"]))

    with caplog.at_level(logging.WARNING):
        specs = list_tracker_specs(tmp_path)

    assert [spec.name for spec in specs] == ["alpha", "zeta"]
    assert "broken.json" in caplog.text
    assert "bad-group.json" in caplog.text


def test_list_skips_a_file_not_named_after_its_spec(tmp_path, caplog):
    write_spec(tmp_path, spec_values(name="alpha"))
    (tmp_path / "other-name.json").write_text(json.dumps(spec_values(name="beta")), encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        specs = list_tracker_specs(tmp_path)

    assert [spec.name for spec in specs] == ["alpha"]
    assert "other-name.json" in caplog.text
