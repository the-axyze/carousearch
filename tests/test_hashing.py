from datetime import UTC, datetime
from typing import Any

import pytest

from carousearch.carousell.parse import parse_listing_detail_response, parse_search_response
from carousearch.filters.schema import Condition, ListingDetail, MeetupLocation, SearchRequest, SortOrder
from carousearch.market.hashing import listing_content_hash, listing_page_hash, search_request_hash

from fixture_files import load_json_fixture


def sample_listing():
    return parse_search_response(load_json_fixture("search_price_condition.json")).listings[0]


def test_content_hash_is_sixteen_hex_characters() -> None:
    content_hash = listing_content_hash(sample_listing())

    assert len(content_hash) == 16
    assert int(content_hash, 16) >= 0


def test_content_hash_ignores_likes_thumbnail_and_timestamps() -> None:
    listing = sample_listing()
    varied = listing.model_copy(
        update={
            "like_count": listing.like_count + 40,
            "thumbnail_url": "https://media.karousell.com/media/photos/products/other.jpg",
            "posted_or_bumped_at": None,
            "seller_username": "someone_else",
        }
    )

    assert listing_content_hash(varied) == listing_content_hash(listing)


def test_content_hash_changes_on_price_title_and_condition() -> None:
    listing = sample_listing()
    original = listing_content_hash(listing)

    assert listing_content_hash(listing.model_copy(update={"price": 1.0})) != original
    assert listing_content_hash(listing.model_copy(update={"price": None})) != original
    assert listing_content_hash(listing.model_copy(update={"title": listing.title + " (faulty)"})) != original
    other_condition = Condition.HEAVILY_USED if listing.condition != Condition.HEAVILY_USED else Condition.BRAND_NEW
    assert listing_content_hash(listing.model_copy(update={"condition": other_condition})) != original
    assert listing_content_hash(listing.model_copy(update={"condition": None})) != original


def test_content_hash_treats_integer_and_float_prices_alike() -> None:
    listing = sample_listing()

    as_int = listing.model_copy(update={"price": 750})
    as_float = listing.model_copy(update={"price": 750.0})

    assert listing_content_hash(as_int) == listing_content_hash(as_float)


def listing_detail(**changes: Any) -> ListingDetail:
    detail = parse_listing_detail_response(load_json_fixture("listing_detail.json"))
    return detail.model_copy(update={"display_fields": {"field_a": "Value A", "field_b": "Value B"}} | changes)


def test_equal_pages_have_equal_sixteen_character_hashes() -> None:
    page_hash = listing_page_hash(listing_detail())

    assert page_hash == listing_page_hash(listing_detail())
    assert len(page_hash) == 16
    assert int(page_hash, 16) >= 0


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Another title"},
        {"description": "Another description"},
        {"condition_label": "Another condition"},
        {"image_urls": ["https://example.com/1.jpg"]},
        {"meetup_available": False},
        {"mailing_available": True},
        {"meetup_locations": [MeetupLocation(name="Place A", address=None, latitude=None, longitude=None)]},
        {"display_fields": {"field_a": "Value A", "field_b": "Value B", "field_c": "Value C"}},
        {"display_fields": {"field_a": "Value A", "field_b": "Another value"}},
    ],
)
def test_page_hash_changes_with_what_the_seller_wrote(change: dict[str, Any]) -> None:
    assert listing_page_hash(listing_detail(**change)) != listing_page_hash(listing_detail())


@pytest.mark.parametrize(
    "change",
    [
        {"price": 1.0},
        {"like_count": 999},
        {"raw": {}},
        {"created_at": datetime(2026, 1, 1, tzinfo=UTC)},
        {"last_modified_at": datetime(2026, 1, 1, tzinfo=UTC)},
        {"seller_username": "someone_else", "seller_id": "1", "seller_rating": 1.0, "seller_review_count": 0},
        {"seller_joined_at": None, "seller_response_rate": None, "seller_verification": None},
        *[
            {"display_fields": {"field_a": "Value A", "field_b": "Value B", excluded_name: "Any text"}}
            for excluded_name in ["price", "likes_count", "popular_listing_nudge", "time_created"]
        ],
        {"display_fields": {"field_b": "Value B", "field_a": "Value A"}},
    ],
)
def test_page_hash_ignores_what_changes_without_an_edit(change: dict[str, Any]) -> None:
    assert listing_page_hash(listing_detail(**change)) == listing_page_hash(listing_detail())


def test_request_hash_ignores_page_cursor_and_page_size() -> None:
    request = SearchRequest(query="iphone 15 pro", price_max=1500, conditions=[Condition.LIKE_NEW])

    assert search_request_hash(request.model_copy(update={"page_cursor": "abc"})) == search_request_hash(request)
    assert search_request_hash(request.model_copy(update={"page_size": 48})) == search_request_hash(request)


def test_request_hash_changes_with_filters() -> None:
    request = SearchRequest(query="iphone 15 pro", price_max=1500)
    original = search_request_hash(request)

    assert len(original) == 16
    assert search_request_hash(request.model_copy(update={"query": "iphone 15"})) != original
    assert search_request_hash(request.model_copy(update={"price_max": 1400.0})) != original
    assert search_request_hash(request.model_copy(update={"sort": SortOrder.RECENT})) != original
    assert search_request_hash(request.model_copy(update={"conditions": [Condition.LIKE_NEW]})) != original
