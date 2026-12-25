"""A price tracker's fact reading, pure parts: the key a set of facts is stored under, which listings need reading,
the text block the worker model reads per listing, and typing its answer.

Pure: no I/O. market/tracker.py fetches the listing pages, calls the worker model and stores the facts. The field
specs, their typing and the description cut are agent/extraction.py's and agent/judging.py's.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from carousearch.agent.extraction import FieldSpec, coerce_value
from carousearch.agent.judging import cut_description
from carousearch.storage import ListingFacts, ListingRow

FIELDS_KEY_LENGTH = 16


def fields_key(specs: Sequence[FieldSpec], model_name: str) -> str:
    """The key facts are stored under: changes when any field spec or the worker model does, so every listing is
    read again."""
    canonical = json.dumps(
        [[spec.model_dump(mode="json") for spec in specs], model_name], sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:FIELDS_KEY_LENGTH]


def listings_needing_facts(rows: Sequence[ListingRow], facts: Mapping[str, ListingFacts]) -> list[str]:
    """The ids of rows with no facts, or whose facts are older than the row's last change, in row order."""
    return [
        row.listing_id
        for row in rows
        if row.listing_id not in facts or facts[row.listing_id].extracted_at < row.last_changed_at
    ]


def watched_listings_needing_facts(
    listing_ids: Sequence[str], facts: Mapping[str, ListingFacts], version_times: Mapping[str, datetime]
) -> list[str]:
    """The ids with no facts, or whose latest stored version is newer than their facts, in the order given."""
    return [
        listing_id
        for listing_id in listing_ids
        if listing_id not in facts
        or (listing_id in version_times and version_times[listing_id] > facts[listing_id].extracted_at)
    ]


def tracked_listing_block(row: ListingRow, description: str | None) -> str:
    """agent.extraction.listing_text_block's shape with the listed price after the title: the model needs it to
    tell a part payment from a full price."""
    body = cut_description(description) if description else "(no description available)"
    return f'<listing id="{row.listing_id}">\nTitle: {row.title}\nListed price: {row.price_display}\nText:\n{body}\n</listing>'


def typed_facts(specs: Sequence[FieldSpec], answer_row: Mapping[str, Any]) -> dict[str, Any]:
    """Every spec's name mapped to the model's value for it, typed (None when missing or not fitting the type)."""
    return {spec.name: coerce_value(spec, answer_row.get(spec.name)) for spec in specs}
