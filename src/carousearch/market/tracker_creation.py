"""Making a new tracker from a template (Carousell, model and SQLite I/O): harvest the new search and sample its
titles, then have the model adapt the template's fields.

Saving and the first refresh are the caller's. The pure parts are in market/tracker_drafting.py; the model call is
market/field_drafter.py's, injected through the FieldDrafting protocol so this module never loads Pydantic AI.
"""

import logging
import sqlite3
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Protocol

from pydantic import ValidationError

from carousearch import storage
from carousearch.agent.extraction import FieldSpec
from carousearch.carousell.client import CarousellClient
from carousearch.filters.schema import SearchRequest
from carousearch.market.harvest import harvest
from carousearch.market.limits import HarvestLimits
from carousearch.market.tracker_drafting import FieldDraftError, adapted_fields, new_tracker_spec
from carousearch.market.tracker_spec import TrackerSpec

logger = logging.getLogger(__name__)

MAX_SAMPLE_TITLES = 60
NO_LISTINGS_TEXT = "No listings found. Nothing saved."
FIELDS_DID_NOT_FIT_TEXT = "The drafted fields did not fit. Nothing saved."


class TrackerCreationError(Exception):
    """A new tracker cannot be made; the message is short enough to show on the page."""


class FieldDrafting(Protocol):  # market.field_drafter.FieldDrafter satisfies it
    async def draft_fields(
        self, template: TrackerSpec, title: str, listing_titles: Sequence[str]
    ) -> list[FieldSpec]: ...


def harvest_sample_titles(
    client: CarousellClient,
    connection: sqlite3.Connection,
    search: SearchRequest,
    limits: HarvestLimits,
    clock: Callable[[], datetime],
    limit: int = MAX_SAMPLE_TITLES,
) -> list[str]:
    """Harvest the new search (market.harvest.harvest, the default reuse window) and return the titles of its first
    `limit` listings. No listings raises TrackerCreationError(NO_LISTINGS_TEXT); a blocked request raises
    CarousellBlockedError."""
    outcome = harvest(client, connection, search, limits, clock)
    if not outcome.listing_ids:
        raise TrackerCreationError(NO_LISTINGS_TEXT)
    return [row.title for row in storage.load_listing_rows(connection, outcome.listing_ids[:limit])]


async def draft_tracker_spec(
    drafter: FieldDrafting,
    template: TrackerSpec,
    name: str,
    title: str,
    search: SearchRequest,
    listing_titles: Sequence[str],
) -> TrackerSpec:
    """The new spec from the model's fields. Fields that do not fit raise TrackerCreationError(FIELDS_DID_NOT_FIT_TEXT)
    (the reason goes to the log); a model failure raises Pydantic AI's error."""
    drafted = await drafter.draft_fields(template, title, listing_titles)
    try:
        return new_tracker_spec(template, name, title, search, adapted_fields(template, drafted))
    except (FieldDraftError, ValidationError) as error:
        logger.warning("The drafted fields for tracker %s did not fit: %s", name, error)
        raise TrackerCreationError(FIELDS_DID_NOT_FIT_TEXT) from error
