"""A tracker spec: where its listings come from (searches to harvest, or a category `carousearch scrape` watches), the
fields to read from each listing, which listings to keep and how to group them (one to three group_by fields; with
three, the first splits the tracker into groups shown one at a time). One JSON file per tracker, in <data dir>/trackers/.

The model, its validators and `spec_name_for` are pure. `load_tracker_spec`, `list_tracker_specs`, `find_tracker_spec`
and `save_tracker_spec` do file I/O.
"""

import logging
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from carousearch.agent.extraction import FieldSpec
from carousearch.filters.schema import SearchRequest
from carousearch.market.limits import HarvestLimits

logger = logging.getLogger(__name__)

TRACKERS_DIR_NAME = "trackers"  # inside the data folder
NON_NAME_CHARACTERS = re.compile(r"[^a-z0-9]+")
MAX_NAME_LENGTH = 40  # TrackerSpec.name's pattern


class KeepRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str  # the name of an enum field in TrackerSpec.fields
    values: list[str]  # a listing is kept when its value for that field is one of these


class TrackerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9-]{1,40}$")  # the file name and the URL part
    title: str = Field(min_length=1, max_length=60)  # shown as the page heading
    searches: list[SearchRequest] = Field(default_factory=list, max_length=3)
    # A category `carousearch scrape` watches: the tracker reads that category's open listings instead of harvesting
    # searches of its own. A spec has searches or a watched category, not both.
    watched_category: str | None = Field(default=None, pattern=r"^\d+$")
    limits: HarvestLimits = Field(default_factory=HarvestLimits)
    fields: list[FieldSpec] = Field(min_length=1, max_length=8)
    keep: KeepRule | None = None
    # field names; a date field groups by month; with three, the first splits the tracker into groups
    group_by: list[str] = Field(min_length=1, max_length=3)
    max_new_details: int = Field(default=150, ge=1, le=300)  # listing pages fetched in one refresh at most

    @field_validator("searches")
    @classmethod
    def searches_start_at_page_one(cls, searches: list[SearchRequest]) -> list[SearchRequest]:
        if any(search.page_cursor is not None for search in searches):
            raise ValueError("searches in a tracker spec must not have a page_cursor")
        return searches

    @field_validator("fields")
    @classmethod
    def field_names_are_unique(cls, fields: list[FieldSpec]) -> list[FieldSpec]:
        names = [field.name for field in fields]
        if len(names) != len(set(names)):
            raise ValueError("field names must be unique")
        return fields

    @model_validator(mode="after")
    def source_group_by_and_keep_are_valid(self) -> "TrackerSpec":
        if bool(self.searches) == (self.watched_category is not None):
            raise ValueError("a tracker needs searches or a watched_category, not both")
        fields_by_name = {field.name: field for field in self.fields}
        for name in self.group_by:
            if name not in fields_by_name:
                raise ValueError(f"group_by names {name!r}, which is not a field")
        if self.keep is not None:
            keep_field = fields_by_name.get(self.keep.field)
            if keep_field is None or keep_field.type != "enum":
                raise ValueError(f"keep.field {self.keep.field!r} must name a field of type enum")
            unknown_values = [value for value in self.keep.values if value not in (keep_field.enum_values or [])]
            if unknown_values:
                raise ValueError(f"keep.values {unknown_values} are not among the enum_values of {keep_field.name!r}")
        return self


def load_tracker_spec(path: Path) -> TrackerSpec:
    """A TrackerSpec from a JSON file; an unreadable file raises ValueError and an invalid spec ValidationError."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"could not read the tracker spec: {error}") from error
    # Malformed JSON also surfaces as a ValidationError.
    return TrackerSpec.model_validate_json(text)


def list_tracker_specs(directory: Path) -> list[TrackerSpec]:
    """Every valid spec in the folder, sorted by name; an invalid file, or one not named <spec name>.json, is skipped
    with a warning, and a missing folder gives an empty list."""
    specs: list[TrackerSpec] = []
    for path in sorted(directory.glob("*.json")):
        try:
            spec = load_tracker_spec(path)
        except (ValidationError, ValueError) as error:
            logger.warning("Skipped the tracker spec %s: %s", path.name, error)
            continue
        if spec.name != path.stem:
            logger.warning("Skipped the tracker spec %s: its name is %r; name the file %s.json", path.name, spec.name,
                           spec.name)
            continue
        specs.append(spec)
    return sorted(specs, key=lambda spec: spec.name)


def find_tracker_spec(directory: Path, name: str) -> TrackerSpec | None:
    """The valid spec with this name in the folder, or None."""
    return next((spec for spec in list_tracker_specs(directory) if spec.name == name), None)


def save_tracker_spec(directory: Path, spec: TrackerSpec) -> Path:
    """Write the spec to <directory>/<spec name>.json, making the folder if needed. Never overwrites: an existing
    file raises FileExistsError."""
    directory.mkdir(parents=True, exist_ok=True)
    path = tracker_spec_path(directory, spec.name)
    with path.open("x", encoding="utf-8") as file:
        file.write(spec.model_dump_json(indent=2, exclude_defaults=True) + "\n")
    return path


def tracker_spec_path(directory: Path, name: str) -> Path:
    return directory / f"{name}.json"


def spec_name_for(title: str) -> str:
    """The spec name for a title: lower case, every run of other characters one hyphen, at most 40 characters,
    no hyphen at either end. "Other  Item (2)" -> "other-item-2"; "" when the title has no letter or digit."""
    return NON_NAME_CHARACTERS.sub("-", title.lower()).strip("-")[:MAX_NAME_LENGTH].strip("-")
