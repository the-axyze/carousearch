"""Unit tests for market.facts (pure): the fields key, which listings need reading, the listing block and typing."""

from datetime import UTC, datetime, timedelta

from carousearch.agent.extraction import FieldSpec
from carousearch.market.facts import (
    fields_key,
    listings_needing_facts,
    tracked_listing_block,
    typed_facts,
    watched_listings_needing_facts,
)
from carousearch.storage import ListingFacts, ListingRow

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

VARIANT = FieldSpec(name="variant", type="enum", enum_values=["A", "B"], hint="The variant stated.")
EXPIRY = FieldSpec(name="expiry", type="date", hint="The expiry date stated.")
COUNT = FieldSpec(name="count", type="int", hint="How many are offered.")


def make_row(listing_id: str, last_changed_at: datetime = NOON, **overrides) -> ListingRow:
    values = {
        "listing_id": listing_id,
        "title": f"Listing {listing_id}",
        "price": 100.0,
        "currency": "SGD",
        "price_display": "S$100",
        "condition": None,
        "condition_label": None,
        "like_count": 0,
        "seller_username": None,
        "seller_id": None,
        "thumbnail_url": None,
        "listing_url": f"https://www.carousell.sg/p/{listing_id}/",
        "posted_or_bumped_at": None,
        "posted_or_bumped_kind": None,
        "content_hash": "hash",
        "first_seen_at": NOON - timedelta(days=1),
        "last_seen_at": NOON,
        "last_changed_at": last_changed_at,
    }
    values.update(overrides)
    return ListingRow(**values)


# --- fields_key -------------------------------------------------------------------


def test_fields_key_is_stable_and_short() -> None:
    key = fields_key([VARIANT, EXPIRY], "provider:model")

    assert key == fields_key([VARIANT, EXPIRY], "provider:model")
    assert len(key) == 16
    int(key, 16)  # hex


def test_fields_key_changes_with_a_field_or_the_model() -> None:
    key = fields_key([VARIANT, EXPIRY], "provider:model")
    changed_hint = VARIANT.model_copy(update={"hint": "The variant the seller states."})

    assert fields_key([changed_hint, EXPIRY], "provider:model") != key
    assert fields_key([VARIANT], "provider:model") != key
    assert fields_key([VARIANT, EXPIRY], "provider:other-model") != key


# --- listings_needing_facts --------------------------------------------------------


def test_listings_without_facts_need_reading_in_row_order() -> None:
    rows = [make_row("3"), make_row("1"), make_row("2")]
    facts = {"1": ListingFacts("1", {"variant": "A"}, NOON)}

    assert listings_needing_facts(rows, facts) == ["3", "2"]


def test_a_listing_changed_after_its_facts_is_read_again() -> None:
    rows = [make_row("1", last_changed_at=NOON + timedelta(hours=1)), make_row("2", last_changed_at=NOON)]
    facts = {
        "1": ListingFacts("1", {"variant": "A"}, NOON),
        "2": ListingFacts("2", {"variant": "B"}, NOON),
    }

    assert listings_needing_facts(rows, facts) == ["1"]


# --- watched_listings_needing_facts ---------------------------------------------------


def test_watched_listings_without_facts_need_reading_in_the_order_given() -> None:
    facts = {"1": ListingFacts("1", {"variant": "A"}, NOON)}

    assert watched_listings_needing_facts(["3", "1", "2"], facts, {"3": NOON, "1": NOON}) == ["3", "2"]


def test_a_watched_listing_with_a_version_newer_than_its_facts_is_read_again() -> None:
    facts = {listing_id: ListingFacts(listing_id, {"variant": "A"}, NOON) for listing_id in ["newer", "older"]}
    version_times = {"newer": NOON + timedelta(hours=1), "older": NOON - timedelta(hours=1)}

    assert watched_listings_needing_facts(["older", "newer"], facts, version_times) == ["newer"]


def test_a_watched_listing_with_facts_and_no_version_is_not_read_again() -> None:
    facts = {"1": ListingFacts("1", {"variant": "A"}, NOON)}

    assert watched_listings_needing_facts(["1"], facts, {}) == []


# --- tracked_listing_block ------------------------------------------------------------


def test_block_holds_only_the_listing_and_three_labels() -> None:
    row = make_row("42", title="Item for sale", price_display="S$1,250")

    block = tracked_listing_block(row, "Bought last year. Expires Jan 2030.")

    assert block == (
        '<listing id="42">\nTitle: Item for sale\nListed price: S$1,250\n'
        "Text:\nBought last year. Expires Jan 2030.\n</listing>"
    )


def test_block_without_a_description_says_so() -> None:
    block = tracked_listing_block(make_row("42"), None)

    assert "Text:\n(no description available)\n" in block


def test_block_cuts_a_long_description() -> None:
    block = tracked_listing_block(make_row("42"), "word " * 1000)

    assert "[cut]" in block


# --- typed_facts -------------------------------------------------------------------


def test_typed_facts_types_every_field_and_fills_missing_ones() -> None:
    answer_row = {"listing_id": "42", "variant": "a", "expiry": "Jan 2030", "extra": "ignored"}

    facts = typed_facts([VARIANT, EXPIRY, COUNT], answer_row)

    assert facts == {"variant": "A", "expiry": "2030-01-01", "count": None}


def test_typed_facts_drops_a_value_that_does_not_fit() -> None:
    facts = typed_facts([VARIANT, EXPIRY], {"variant": "C", "expiry": "soon"})

    assert facts == {"variant": None, "expiry": None}
