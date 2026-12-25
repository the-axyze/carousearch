"""The CSV files of a category scrape: one row per watched listing, with fixed columns for what every listing has and
one column per display field Carousell shows in the category; and one row per change of the run, with the same listing
columns after the change. The rows and columns are pure; `write_listings_csv` and `write_changes_csv` write the files.
"""

import csv
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from carousearch.filters.schema import ListingDetail
from carousearch.market.listing_watch import ListingEvent, ListingStatus, WatchedListing

FIXED_COLUMNS = (
    "listing_id", "listing_url", "title", "price", "currency", "price_display", "original_price", "like_count",
    "people_want_this", "status", "status_updated_at", "condition", "category_id", "category_name", "description",
    "created_at", "last_modified_at", "expires_at", "photo_count", "photo_urls", "meetup_available",
    "mailing_available", "meetup_locations", "seller_username", "seller_id", "seller_type", "seller_joined_at",
    "seller_rating", "seller_review_count", "seller_response_rate", "seller_positive_reviews",
    "seller_neutral_reviews", "seller_negative_reviews", "seller_followers", "seller_mobile_verified",
    "seller_id_verified",
)
CHANGE_COLUMNS = ("detected_at", "change", "old_value", "new_value")
# Display fields whose content the fixed columns already carry.
DISPLAY_FIELDS_IN_FIXED_COLUMNS = frozenset(
    {"title", "price", "description", "collection", "time_created", "likes_count"}
)
PEOPLE_WANT_THIS_FIELD = "popular_listing_nudge"  # shown as e.g. "13 people also want this!"
LIST_SEPARATOR = " | "

_LEADING_INTEGER = re.compile(r"\d[\d,]*")  # Carousell writes thousands as "1,200"


def leading_integer(text: str | None) -> int | None:
    """The whole number a text starts with ("13 people also want this!" -> 13); None when it starts with none."""
    match = _LEADING_INTEGER.match(text or "")
    return int(match.group().replace(",", "")) if match else None


def export_row(detail: ListingDetail, status: ListingStatus) -> dict[str, Any]:
    """One listing's fixed columns, in FIXED_COLUMNS order; None (an empty cell) for what the listing lacks. `status`
    is the watch's: a deleted listing's last stored page still says it was open."""
    raw = detail.raw
    raw_flags = raw.get("flags") or {}
    raw_seller = raw.get("seller") or {}
    verification = detail.seller_verification
    return {
        "listing_id": detail.id,
        "listing_url": detail.listing_url,
        "title": detail.title,
        "price": detail.price,
        "currency": detail.currency,
        "price_display": detail.price_display,
        "original_price": raw.get("original_price_formatted"),
        "like_count": detail.like_count,
        "people_want_this": leading_integer(detail.display_fields.get(PEOPLE_WANT_THIS_FIELD)),
        "status": status.value,
        "status_updated_at": raw.get("status_updated"),
        "condition": detail.condition_label,
        "category_id": detail.category_id,
        "category_name": detail.category_name,
        "description": detail.description,
        "created_at": detail.created_at.isoformat() if detail.created_at else None,
        "last_modified_at": detail.last_modified_at.isoformat() if detail.last_modified_at else None,
        "expires_at": raw.get("expiry_date"),
        "photo_count": len(detail.image_urls),
        "photo_urls": LIST_SEPARATOR.join(detail.image_urls),
        "meetup_available": detail.meetup_available,
        "mailing_available": detail.mailing_available,
        "meetup_locations": LIST_SEPARATOR.join(location.name for location in detail.meetup_locations),
        "seller_username": detail.seller_username,
        "seller_id": detail.seller_id,
        "seller_type": raw_flags.get("seller_type"),
        "seller_joined_at": detail.seller_joined_at.isoformat() if detail.seller_joined_at else None,
        "seller_rating": detail.seller_rating,
        "seller_review_count": detail.seller_review_count,
        "seller_response_rate": detail.seller_response_rate,
        "seller_positive_reviews": raw_seller.get("positive_reviews_count"),
        "seller_neutral_reviews": raw_seller.get("neutral_reviews_count"),
        "seller_negative_reviews": raw_seller.get("negative_reviews_count"),
        "seller_followers": raw_seller.get("followers_count"),
        "seller_mobile_verified": verification.mobile_verified if verification else None,
        "seller_id_verified": verification.id_verified if verification else None,
    }


def display_columns(details: Sequence[ListingDetail]) -> list[str]:
    """The display field names found on any listing, sorted, without DISPLAY_FIELDS_IN_FIXED_COLUMNS. A display field
    named like a fixed column is left out; the fixed column wins."""
    names = {name for detail in details for name in detail.display_fields}
    return sorted(names - DISPLAY_FIELDS_IN_FIXED_COLUMNS - set(FIXED_COLUMNS))


def write_listings_csv(path: Path, listings: Sequence[tuple[WatchedListing, ListingDetail]]) -> None:
    """One row per watched listing: the fixed columns, then one column per display field."""
    display_names = display_columns([detail for _, detail in listings])
    rows = [_listing_row(watched, detail, display_names) for watched, detail in listings]
    _write_csv(path, [*FIXED_COLUMNS, *display_names], rows)


def write_changes_csv(
    path: Path, events: Sequence[ListingEvent], listings: Sequence[tuple[WatchedListing, ListingDetail]]
) -> None:
    """One row per event: CHANGE_COLUMNS, then the listing's columns as in the main file. A listing with no stored
    page (deleted before it was ever seen with one) has only its id."""
    display_names = display_columns([detail for _, detail in listings])
    listing_rows = {watched.listing_id: _listing_row(watched, detail, display_names) for watched, detail in listings}
    rows = [
        _change_cells(event) | listing_rows.get(event.listing_id, {"listing_id": event.listing_id}) for event in events
    ]
    _write_csv(path, [*CHANGE_COLUMNS, *FIXED_COLUMNS, *display_names], rows)


def _listing_row(watched: WatchedListing, detail: ListingDetail, display_names: Sequence[str]) -> dict[str, Any]:
    display_cells = {name: detail.display_fields.get(name, "") for name in display_names}
    return display_cells | export_row(detail, watched.status)


def _change_cells(event: ListingEvent) -> dict[str, Any]:
    return {
        "detected_at": event.detected_at.isoformat(),
        "change": event.kind.value,
        "old_value": event.old_value,
        "new_value": event.new_value,
    }


def _write_csv(path: Path, column_names: Sequence[str], rows: Sequence[dict[str, Any]]) -> None:
    """A header and the rows; UTF-8 with a BOM so a spreadsheet reads it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=column_names)
        writer.writeheader()
        writer.writerows(rows)
