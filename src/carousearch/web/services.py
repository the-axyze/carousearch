"""The web app's blocking work: a screened Carousell search and a listing's detail, plus two short memories.

Everything here is synchronous. Routes run it in a worker thread, one call at a time (`WebServices.turn`),
because the Carousell client, its rate limiter and the SQLite connection must not be used by two threads at once.
An Ask run (web/prompt_runs.py) and a tracker job (web/tracker_jobs.py) hold the same turn for
their whole run.
"""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from carousearch.agent.judge_cache import JudgementCache, MemoryJudgementCache
from carousearch.agent.settings import AgentSettings
from carousearch.config import DEFAULT_TRACKER_MODEL
from carousearch.filters.schema import CategoryFilter, ListingDetail, SearchRequest, SearchResult
from carousearch.language_models import ProviderKeys
from carousearch.outreach.service import OutreachService
from carousearch.screening.models import ScreenedListing
from carousearch.screening.pipeline import ScreeningServices, screen_listings
from carousearch.web.outreach_runs import OutreachBatchRegistry
from carousearch.web.prompt_runs import PromptRunRegistry
from carousearch.web.tracker_jobs import TrackerJobRegistry
from carousearch.web.view_models import ScreenedPage

if TYPE_CHECKING:  # Pydantic AI is imported only when an Ask run starts (web/prompt_runs.py)
    from pydantic_ai.models import Model

logger = logging.getLogger(__name__)

# The same search again within this window (the "Hide multi-item" switch, a debounced keystroke that lands
# after Enter, the back button) is answered from memory instead of from Carousell.
RECENT_SEARCH_WINDOW = timedelta(minutes=2)
RECENT_SEARCH_LIMIT = 20
RECENT_SCREENING_LIMIT = 2000


class CarousellSource(Protocol):
    """What the web app needs from Carousell (CarousellClient satisfies it). get_photo and get_category_filters are
    for the Ask agent's tools."""

    def search(self, request: SearchRequest) -> SearchResult: ...

    def get_listing(self, listing_id: str) -> ListingDetail: ...

    def get_photo(self, url: str) -> bytes: ...

    def get_category_filters(self, category_id: str) -> list[CategoryFilter]: ...


class RecentSearches:
    """The screened pages of the last few searches, each kept for `window`."""

    def __init__(self, window: timedelta = RECENT_SEARCH_WINDOW, limit: int = RECENT_SEARCH_LIMIT) -> None:
        self._window = window
        self._limit = limit
        self._pages: OrderedDict[str, tuple[datetime, ScreenedPage]] = OrderedDict()

    def get(self, request: SearchRequest, now: datetime) -> ScreenedPage | None:
        entry = self._pages.get(request.model_dump_json())
        if entry is None or now - entry[0] > self._window:
            return None
        return entry[1]

    def remember(self, request: SearchRequest, page: ScreenedPage, now: datetime) -> None:
        key = request.model_dump_json()
        self._pages[key] = (now, page)
        keep_newest(self._pages, key, self._limit)


class RecentScreenings:
    """The latest screening of each listing shown, so a card's Details panel lists the same tags as the card."""

    def __init__(self, limit: int = RECENT_SCREENING_LIMIT) -> None:
        self._limit = limit
        self._by_listing_id: OrderedDict[str, ScreenedListing] = OrderedDict()

    def get(self, listing_id: str) -> ScreenedListing | None:
        return self._by_listing_id.get(listing_id)

    def remember(self, screened: Sequence[ScreenedListing]) -> None:
        for item in screened:
            self._by_listing_id[item.listing.id] = item
            keep_newest(self._by_listing_id, item.listing.id, self._limit)


def keep_newest(entries: OrderedDict, newest_key: str, limit: int) -> None:
    entries.move_to_end(newest_key)
    while len(entries) > limit:
        entries.popitem(last=False)


@dataclass
class WebServices:
    """Everything the routes need. Built once when the app starts (web.app) and kept in `app.state.services`."""

    carousell: CarousellSource
    screening: ScreeningServices  # its client is the same Carousell client; its clock is the app's clock
    price_lookup_enabled: bool  # False when the worker model's API key is not set (NoopPriceResolver)
    close: Callable[[], None] = field(default=lambda: None)
    recent_searches: RecentSearches = field(default_factory=RecentSearches)
    recent_screenings: RecentScreenings = field(default_factory=RecentScreenings)
    # Held around every call into the functions below, and for the whole of an Ask run; see the module docstring.
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    agent: AgentSettings = field(default_factory=AgentSettings)  # Ask mode: models, budgets, provider keys
    agent_model: "Model | None" = None  # replaces the planner model the settings name; tests inject a scripted one
    agent_worker_model: "Model | None" = None  # replaces the worker model, likewise
    judgement_cache: JudgementCache = field(default_factory=MemoryJudgementCache)  # the database's, from web.app
    runs_root: Path | None = None  # Ask runs keep their files in <runs_root>/runs/...; None: a temporary folder
    knowledge_dir: Path | None = None  # the owner's knowledge notes (knowledge/); None: none are read or saved
    prompt_runs: PromptRunRegistry = field(default_factory=PromptRunRegistry)  # Ask mode's recent runs
    outreach: OutreachService | None = None  # drafting and sending offer messages; None: the panel is hidden
    outreach_missing_key: str | None = None  # the variable the drafting model needs and lacks, if any
    outreach_batches: OutreachBatchRegistry = field(default_factory=OutreachBatchRegistry)
    public_demo: bool = False  # WEB_PUBLIC_DEMO / --public: the pages say messages are not sent
    data_dir: Path | None = None  # the data folder the /prices pages read; None: no trackers and no database
    tracker_model: str = DEFAULT_TRACKER_MODEL  # TRACKER_MODEL: the stored facts are keyed by it
    tracker_keys: ProviderKeys = field(default_factory=ProviderKeys)  # the tracker model's provider keys
    tracker_missing_key: str | None = None  # the variable the tracker model needs and lacks; None: Add/Refresh work
    tracker_language_model: "Model | None" = None  # replaces the tracker model; tests inject a FunctionModel
    tracker_jobs: TrackerJobRegistry = field(default_factory=TrackerJobRegistry)  # /prices' Add and Refresh


def search_and_screen(request: SearchRequest, services: WebServices) -> ScreenedPage:
    """One page of results, screened (rules, budgeted detail fetches, price lookup); a recent repeat is free."""
    now = services.screening.clock()
    remembered = services.recent_searches.get(request, now)
    if remembered is not None:
        logger.info("Search answered from memory")
        return remembered
    filters = request.model_dump(mode="json", exclude_defaults=True, exclude={"page_cursor", "page_size"})
    logger.info("Carousell search %s (%s)", filters, "next page" if request.page_cursor else "first page")
    result = services.carousell.search(request)
    screened = screen_listings(result.listings[: request.page_size], request, services.screening)
    page = ScreenedPage(listings=screened, total_display=result.total_display, next_page=result.next_page)
    services.recent_searches.remember(request, page, now)
    services.recent_screenings.remember(screened)
    return page


@dataclass(frozen=True)
class LoadedListing:
    detail: ListingDetail
    screened: ScreenedListing | None  # None when the listing was not in a recent search (e.g. after a restart)


def load_listing(listing_id: str, services: WebServices) -> LoadedListing:
    """The detail from the listing's screening, else the 12-hour detail cache, else Carousell (then cached)."""
    screened = services.recent_screenings.get(listing_id)
    if screened is not None and screened.detail is not None:
        return LoadedListing(screened.detail, screened)
    store = services.screening.store
    now = services.screening.clock()
    detail = store.load_detail(listing_id, now)
    if detail is None:
        logger.info("Carousell listing detail %s", listing_id)
        detail = services.carousell.get_listing(listing_id)
        store.save_detail(detail, now)
    return LoadedListing(detail, screened)
