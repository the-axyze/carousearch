"""Stable short hashes for listings and search requests. Pure functions, no I/O.

`listing_content_hash` decides whether a stored listing's search card "changed" (storage.upsert_listings);
`listing_page_hash` decides whether a watched listing's page was edited (market.listing_watch);
`search_request_hash` identifies a search so a recent harvest of the same request can be reused.
"""

import hashlib
import json

from carousearch.filters.schema import Listing, ListingDetail, SearchRequest

HASH_LENGTH = 16
# Display fields that change without the seller editing the listing, and the price, which is tracked on its own.
DISPLAY_FIELDS_OUTSIDE_PAGE_HASH = frozenset({"price", "likes_count", "popular_listing_nudge", "time_created"})


def listing_content_hash(listing: Listing) -> str:
    """Hash of (title, price, condition), hex, first 16 characters.

    Likes, thumbnails and timestamps are deliberately left out: likes are demand signal, not a market
    move. The price goes through `float` first so that 750 and 750.0 hash the same.
    """
    price = float(listing.price) if listing.price is not None else None
    condition = listing.condition.value if listing.condition else None
    content = json.dumps([listing.title, price, condition], separators=(",", ":"), ensure_ascii=False)
    return _short_sha256(content)


def listing_page_hash(detail: ListingDetail) -> str:
    """Hash of what the seller wrote on a listing's page, hex, first 16 characters: title, description, condition
    label, photo URLs, the meet-up and mailing flags, the meet-up location names and the display fields outside
    DISPLAY_FIELDS_OUTSIDE_PAGE_HASH (sorted by name). Price, status, likes and every timestamp are left out."""
    display_fields = {
        name: text for name, text in detail.display_fields.items() if name not in DISPLAY_FIELDS_OUTSIDE_PAGE_HASH
    }
    content = json.dumps(
        [
            detail.title,
            detail.description,
            detail.condition_label,
            detail.image_urls,
            detail.meetup_available,
            detail.mailing_available,
            [location.name for location in detail.meetup_locations],
            sorted(display_fields.items()),
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return _short_sha256(content)


def search_request_hash(request: SearchRequest) -> str:
    """Hash of the request's filters, hex, first 16 characters; `page_cursor` and `page_size` are ignored.

    Lists are hashed in the order given, so `conditions=[a, b]` and `[b, a]` differ; callers that build
    requests from unordered input must sort enum lists first.
    """
    canonical = request.model_copy(update={"page_cursor": None})
    return _short_sha256(canonical.model_dump_json(exclude={"page_cursor", "page_size"}))


def _short_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:HASH_LENGTH]
