"""Tests for storage's listing_facts table and find_latest_finished_run (temporary SQLite database)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from carousearch import storage
from carousearch.filters.schema import SearchRequest
from carousearch.market.hashing import search_request_hash

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LATER = NOON + timedelta(hours=3)
FIELDS_KEY = "0123456789abcdef"


@pytest.fixture
def connection(tmp_path: Path):
    database = storage.open_database(tmp_path / "carousearch.db")
    yield database
    database.close()


def add_finished_run(connection, request: SearchRequest, started_at: datetime, stop_reason: str) -> int:
    run_id = storage.create_harvest_run(connection, request, search_request_hash(request), started_at)
    storage.finish_harvest_run(connection, run_id, started_at + timedelta(minutes=1), 2, 40, stop_reason)
    return run_id


# --- listing_facts -------------------------------------------------------------


def test_save_then_load_listing_facts(connection) -> None:
    storage.save_listing_facts(connection, FIELDS_KEY, "100", {"variant": "A", "expiry": None}, NOON)

    loaded = storage.load_listing_facts(connection, FIELDS_KEY, ["100", "200"])

    assert loaded == {"100": storage.ListingFacts("100", {"variant": "A", "expiry": None}, NOON)}


def test_a_second_save_replaces_the_facts(connection) -> None:
    storage.save_listing_facts(connection, FIELDS_KEY, "100", {"variant": "A"}, NOON)
    storage.save_listing_facts(connection, FIELDS_KEY, "100", {"variant": "B"}, LATER)

    loaded = storage.load_listing_facts(connection, FIELDS_KEY, ["100"])

    assert loaded["100"].facts == {"variant": "B"}
    assert loaded["100"].extracted_at == LATER


def test_a_different_fields_key_is_kept_apart(connection) -> None:
    storage.save_listing_facts(connection, FIELDS_KEY, "100", {"variant": "A"}, NOON)
    storage.save_listing_facts(connection, "fedcba9876543210", "100", {"variant": "B"}, NOON)

    assert storage.load_listing_facts(connection, FIELDS_KEY, ["100"])["100"].facts == {"variant": "A"}
    assert storage.load_listing_facts(connection, "fedcba9876543210", ["100"])["100"].facts == {"variant": "B"}
    assert storage.load_listing_facts(connection, "another-key", ["100"]) == {}


def test_load_listing_facts_reads_more_ids_than_one_chunk(connection) -> None:
    listing_ids = [str(number) for number in range(storage._QUERY_CHUNK_SIZE + 20)]
    for listing_id in listing_ids:
        storage.save_listing_facts(connection, FIELDS_KEY, listing_id, {"variant": "A"}, NOON)

    loaded = storage.load_listing_facts(connection, FIELDS_KEY, listing_ids)

    assert set(loaded) == set(listing_ids)


# --- find_latest_finished_run ----------------------------------------------------


def test_latest_finished_run_skips_an_error_run(connection) -> None:
    request = SearchRequest(query="test item")
    finished_run_id = add_finished_run(connection, request, NOON - timedelta(days=30), "max_pages")
    add_finished_run(connection, request, NOON, "error")

    latest = storage.find_latest_finished_run(connection, search_request_hash(request))

    assert latest is not None
    assert latest.id == finished_run_id


def test_latest_finished_run_is_the_newest_and_skips_a_running_one(connection) -> None:
    request = SearchRequest(query="test item")
    add_finished_run(connection, request, NOON - timedelta(days=2), "no_more_pages")
    newest_run_id = add_finished_run(connection, request, NOON, "max_pages")
    storage.create_harvest_run(connection, request, search_request_hash(request), LATER)  # still running

    latest = storage.find_latest_finished_run(connection, search_request_hash(request))

    assert latest is not None
    assert latest.id == newest_run_id


def test_latest_finished_run_of_an_unknown_request_is_none(connection) -> None:
    assert storage.find_latest_finished_run(connection, "no-such-hash") is None
