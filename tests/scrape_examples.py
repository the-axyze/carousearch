"""Shared category scrape test data: Carousell's answers to a count, a walk and a detail request, built from the saved
fixtures, for a `FakeCarousell` queue."""

import copy

import httpx

from fixture_files import listing_cards, load_json_fixture

CATEGORY_ID = "1234"  # the category of every listing `detail_response` answers with


def count_response(total: int) -> httpx.Response:
    """The answer to a band's count request when Carousell counts exactly `total` listings."""
    if total == 0:
        return httpx.Response(200, json=load_json_fixture("search_no_results.json"))
    return _search_response(str(total), total)


def capped_count_response() -> httpx.Response:
    """The answer to a band's count request when the band holds more than Carousell counts."""
    return _search_response("1,000+", 1000)


def _search_response(formatted_total: str, total: int) -> httpx.Response:
    response_json = copy.deepcopy(load_json_fixture("search_price_condition.json"))
    response_json["data"]["formattedTotal"] = formatted_total
    response_json["data"]["total"] = {"value": {"low": total, "high": 0, "unsigned": False}}
    return httpx.Response(200, json=response_json)


def walk_response(listing_ids: list[str], card_price: str = "S$579") -> httpx.Response:
    """A band's only results page, holding exactly these listings, all at `card_price` (by default the price
    `detail_response` answers with). The rest of a listing's card depends on its position only, so a listing at the same
    position and price in two walks has an unchanged card."""
    response_json = copy.deepcopy(load_json_fixture("search_price_condition.json"))
    cards = listing_cards(response_json)
    assert len(listing_ids) <= len(cards), "the fixture has fewer cards than requested"
    response_json["data"]["results"] = [
        {"listingCard": card | {"id": listing_id, "price": card_price}}
        for card, listing_id in zip(cards, listing_ids, strict=False)
    ]
    response_json["data"]["hasMore"] = False
    return httpx.Response(200, json=response_json)


def detail_response(
    listing_id: str, status: str = "L", price: str | None = None, description: str | None = None
) -> httpx.Response:
    """The saved listing detail under another listing's id, in CATEGORY_ID."""
    response_json = copy.deepcopy(load_json_fixture("listing_detail.json"))
    listing_json = response_json["data"]["screens"][0]["meta"]["default_value"]
    listing_json["id"] = int(listing_id)
    listing_json["status"] = status
    listing_json["collection"]["id"] = int(CATEGORY_ID)
    if price is not None:
        listing_json["price"] = price
    if description is not None:
        listing_json["description"] = description
    return httpx.Response(200, json=response_json)


def deleted_detail_response() -> httpx.Response:
    """The answer to a deleted listing's detail request: only its status and category are left."""
    response_json = copy.deepcopy(load_json_fixture("listing_detail.json"))
    meta = response_json["data"]["screens"][0]["meta"]
    meta["default_value"] = {"collection": meta["default_value"]["collection"], "status": "D", "id": 0}
    return httpx.Response(200, json=response_json)


def blocked_responses() -> list[httpx.Response]:
    """A Cloudflare challenge, twice: the client starts a new session and asks once more before it gives up."""
    challenge = load_json_fixture("cloudflare_challenge.json")
    return [
        httpx.Response(challenge["status_code"], headers=challenge["headers"], text=challenge["body"]) for _ in range(2)
    ]
