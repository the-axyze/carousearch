"""Shared category scrape test data: Carousell's answers to a count, a walk and a detail request, built from the saved
fixtures, for a `FakeCarousell` queue."""

import copy

import httpx

from fixture_files import listing_cards, load_json_fixture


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


def walk_response(listing_ids: list[str]) -> httpx.Response:
    """A band's only results page, holding exactly these listings."""
    response_json = copy.deepcopy(load_json_fixture("search_price_condition.json"))
    cards = listing_cards(response_json)
    assert len(listing_ids) <= len(cards), "the fixture has fewer cards than requested"
    response_json["data"]["results"] = [
        {"listingCard": card | {"id": listing_id}} for card, listing_id in zip(cards, listing_ids, strict=False)
    ]
    response_json["data"]["hasMore"] = False
    return httpx.Response(200, json=response_json)


def detail_response(listing_id: str) -> httpx.Response:
    """The saved listing detail under another listing's id."""
    response_json = copy.deepcopy(load_json_fixture("listing_detail.json"))
    response_json["data"]["screens"][0]["meta"]["default_value"]["id"] = int(listing_id)
    return httpx.Response(200, json=response_json)


def blocked_responses() -> list[httpx.Response]:
    """A Cloudflare challenge, twice: the client starts a new session and asks once more before it gives up."""
    challenge = load_json_fixture("cloudflare_challenge.json")
    return [
        httpx.Response(challenge["status_code"], headers=challenge["headers"], text=challenge["body"]) for _ in range(2)
    ]
