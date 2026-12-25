"""The category watch's rules: what state a listing is in, what changed since it was last checked, and which listings
must be fetched again.

Three things are tracked per listing, independently: its status, its price and the hash of its page content
(`market.hashing.listing_page_hash`). `storage` keeps them, `market.category_scrape` fetches the pages. Pure, no I/O.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from carousearch.filters.schema import ListingDetail
from carousearch.market.hashing import listing_page_hash


class ListingStatus(StrEnum):
    OPEN = "open"
    RESERVED = "reserved"
    SOLD = "sold"
    INACTIVE = "inactive"
    DELETED = "deleted"
    HIDDEN = "hidden"
    MOVED = "moved"  # out of the watched category's search, and now listed under another category
    UNKNOWN = "unknown"  # a Carousell code not seen before


STATUS_BY_CODE = {
    "L": ListingStatus.OPEN,
    "R": ListingStatus.RESERVED,
    "S": ListingStatus.SOLD,
    "I": ListingStatus.INACTIVE,
    "D": ListingStatus.DELETED,
    "H": ListingStatus.HIDDEN,
}
# Statuses a listing can leave without coming back into the search, so they are checked again while it is out of it.
RECHECKED_STATUSES = frozenset({ListingStatus.OPEN, ListingStatus.RESERVED})


class ChangeKind(StrEnum):
    NEW = "new"
    STATUS_CHANGED = "status_changed"
    PRICE_CHANGED = "price_changed"
    EDITED = "edited"


@dataclass(frozen=True)
class WatchedListing:
    """What the watch knows of one listing of a category: its state when last checked."""

    category_id: str
    listing_id: str
    status: ListingStatus
    price: float | None
    content_hash: str
    first_seen_at: datetime
    last_checked_at: datetime


@dataclass(frozen=True)
class ListingObservation:
    """One listing as a run found it. A deleted listing has no page: price and content_hash are None."""

    listing_id: str
    status: ListingStatus
    price: float | None
    content_hash: str | None


@dataclass(frozen=True)
class ListingEvent:
    """One change of one listing, found by the run that started comparing at `detected_at`."""

    category_id: str
    listing_id: str
    detected_at: datetime
    kind: ChangeKind
    old_value: str | None  # the status word, or the price as text; None for new and edited
    new_value: str | None  # the same; for new, the status word


def status_from_code(code: str | None) -> ListingStatus:
    """The status behind Carousell's code; UNKNOWN for a missing code or one not seen before."""
    return STATUS_BY_CODE.get(code, ListingStatus.UNKNOWN)


def observe_listing(category_id: str, detail: ListingDetail, in_search: bool) -> ListingObservation:
    """Status, price and `listing_page_hash`. The status is MOVED when the listing is out of the category's search and
    `detail.category_id` is set and differs from `category_id`, else it comes from `detail.raw["status"]`. A listing
    in the search is never MOVED: under a parent category its own category is a sub-category."""
    has_moved = not in_search and detail.category_id is not None and detail.category_id != category_id
    return ListingObservation(
        listing_id=detail.id,
        status=ListingStatus.MOVED if has_moved else status_from_code(detail.raw.get("status")),
        price=detail.price,
        content_hash=listing_page_hash(detail),
    )


def deleted_observation(listing_id: str) -> ListingObservation:
    """A listing Carousell answers as deleted, without a page."""
    return ListingObservation(listing_id=listing_id, status=ListingStatus.DELETED, price=None, content_hash=None)


def classify_changes(
    category_id: str, previous: WatchedListing | None, observation: ListingObservation, detected_at: datetime
) -> list[ListingEvent]:
    """No previous row: one NEW event (new_value the status). Otherwise, in this order: STATUS_CHANGED when the
    status differs; PRICE_CHANGED when the observation has a page and its price differs; EDITED when it has a page
    and its hash differs. Empty when nothing differs."""

    def event(kind: ChangeKind, old_value: str | None, new_value: str | None) -> ListingEvent:
        return ListingEvent(category_id, observation.listing_id, detected_at, kind, old_value, new_value)

    if previous is None:
        return [event(ChangeKind.NEW, None, observation.status.value)]
    has_page = observation.content_hash is not None
    events: list[ListingEvent] = []
    if observation.status != previous.status:
        events.append(event(ChangeKind.STATUS_CHANGED, previous.status.value, observation.status.value))
    if has_page and observation.price != previous.price:
        events.append(event(ChangeKind.PRICE_CHANGED, _price_text(previous.price), _price_text(observation.price)))
    if has_page and observation.content_hash != previous.content_hash:
        events.append(event(ChangeKind.EDITED, None, None))
    return events


def next_watched_listing(
    category_id: str, previous: WatchedListing | None, observation: ListingObservation, checked_at: datetime
) -> WatchedListing:
    """The row to store after a check: the observation's status; its price and hash, or the previous ones when it
    has no page; `first_seen_at` kept from the previous row, else `checked_at`."""
    price = observation.price
    content_hash = observation.content_hash
    if content_hash is None:
        price = previous.price if previous else None
        content_hash = previous.content_hash if previous else ""
    return WatchedListing(
        category_id=category_id,
        listing_id=observation.listing_id,
        status=observation.status,
        price=price,
        content_hash=content_hash,
        first_seen_at=previous.first_seen_at if previous else checked_at,
        last_checked_at=checked_at,
    )


def ids_to_recheck(watched: Mapping[str, WatchedListing], ids_in_search: Collection[str]) -> list[str]:
    """Watched listings that are not in the search but whose status is in RECHECKED_STATUSES, sorted."""
    in_search = set(ids_in_search)
    return sorted(
        listing_id
        for listing_id, listing in watched.items()
        if listing_id not in in_search and listing.status in RECHECKED_STATUSES
    )


def ids_with_another_price(
    watched: Mapping[str, WatchedListing], card_prices: Mapping[str, float | None]
) -> list[str]:
    """Watched listings whose search card now shows a price other than the one the watch stored, sorted. This
    catches a price change whose page fetch never happened (the run stopped, or the fetch failed)."""
    return sorted(
        listing_id
        for listing_id, card_price in card_prices.items()
        if listing_id in watched and watched[listing_id].price != card_price
    )


def ids_to_fetch_again(
    watched: Mapping[str, WatchedListing], ids_in_search: Collection[str], card_changed_ids: Collection[str]
) -> set[str]:
    """Listings whose page must be fetched whatever its age: a changed card, a listing in the search whose stored
    status is not OPEN, and `ids_to_recheck`."""
    back_in_search = {
        listing_id
        for listing_id in ids_in_search
        if listing_id in watched and watched[listing_id].status is not ListingStatus.OPEN
    }
    return back_in_search | set(card_changed_ids) | set(ids_to_recheck(watched, ids_in_search))


def _price_text(price: float | None) -> str | None:
    return None if price is None else str(price)
