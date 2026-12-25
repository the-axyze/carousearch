"""The `carousearch` command line: search, listing, harvest, scrape, analyze, track, canary, capture-fixtures, bot,
whoami, web, mcp, ask, eval, account (login, status) and outreach (draft, send, list)."""

import argparse
import asyncio
import json
import logging
import sys
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

import httpx
import uvicorn
from pydantic import ValidationError
from telegram.error import TelegramError

from carousearch import storage
from carousearch.agent.evals import (
    DEFAULT_EVAL_FILE,
    BlockWatch,
    EvalOutcome,
    EvalPrompt,
    load_eval_prompts,
    outcome_summary,
    run_eval_prompts,
)
from carousearch.agent.knowledge import DEFAULT_KNOWLEDGE_DIR, load_notes
from carousearch.agent.plan import SearchPlan
from carousearch.agent.settings import AgentSettings, load_agent_settings
from carousearch.bot.app import create_bot_services, fetch_recent_senders, run_polling
from carousearch.canary import (
    DEFAULT_MINIMUM_LISTINGS,
    CanaryOutcome,
    append_canary_log,
    format_canary_log_line,
    run_canary,
)
from carousearch.carousell.client import CarousellClient, create_carousell_client
from carousearch.carousell.errors import CarousellError
from carousearch.carousell.rate_limit import DEFAULT_JITTER_SECONDS, DEFAULT_MIN_INTERVAL_SECONDS, RateLimiter
from carousearch.config import (
    CANARY_LOG_FILE_NAME,
    DATABASE_FILE_NAME,
    DEFAULT_ENV_FILE,
    DEFAULT_MCP_HTTP_PORT,
    SCRAPES_FOLDER_NAME,
    STATISTICS_FOLDER_NAME,
    TELEGRAM_BOT_TOKEN_VARIABLE,
    TELEGRAM_OWNER_ID_VARIABLE,
    TRACKER_MODEL_VARIABLE,
    WEB_PASSWORD_VARIABLE,
    OutreachSettings,
    TelegramSettings,
    TrackerSettings,
    WebAccessSettings,
    default_data_dir,
    load_outreach_settings,
    load_screening_settings,
    load_telegram_settings,
    load_tracker_settings,
    load_web_access_settings,
)
from carousearch.filters.schema import MAX_PAGE_SIZE, Condition, DealMethod, SearchRequest, SearchResult, SortOrder
from carousearch.fixture_capture import capture_fixtures
from carousearch.language_models import (
    AGENT_PLANNER_MODEL_VARIABLE,
    AGENT_WORKER_MODEL_VARIABLE,
    DEFAULT_PLANNER_MODEL,
    DEFAULT_WORKER_MODEL,
    parse_model_name,
)
from carousearch.market.analysis import AnalysisSpec, analyse
from carousearch.market.category_scrape import scrape_category
from carousearch.market.facts import fields_key
from carousearch.market.harvest import DEFAULT_REUSE_WINDOW, HarvestOutcome, harvest
from carousearch.market.limits import HarvestLimits
from carousearch.market.price_range_render import (
    describe_tracker_refresh,
    render_price_ranges_json,
    render_price_ranges_text,
)
from carousearch.market.price_ranges import price_range_report
from carousearch.market.price_statistics import group_statistics, write_statistics_csv
from carousearch.market.render import render_analysis_json, render_analysis_text
from carousearch.market.scrape_export import write_changes_csv, write_listings_csv
from carousearch.market.scrape_report import render_scrape_report
from carousearch.market.tracker import FactExtractor, load_tracked_listings, refresh_tracker
from carousearch.market.tracker_spec import TRACKERS_DIR_NAME, TrackerSpec, load_tracker_spec
from carousearch.outreach.browser import BrowserError
from carousearch.outreach.models import MessageStatus, OfferRule
from carousearch.outreach.sender import ProgressEvent
from carousearch.outreach.service import (
    LOGIN_TIMEOUT_SECONDS,
    LoginBrowser,
    OutreachService,
    build_browser,
    build_outreach_service,
    wait_for_login,
)
from carousearch.screening.models import ScreenedListing
from carousearch.screening.pipeline import DEFAULT_MAX_DETAIL_FETCHES, ScreeningServices, screen_listings
from carousearch.screening.price_resolver import (
    ModelPriceResolver,
    NoopPriceResolver,
    PriceResolver,
    build_price_resolver,
)
from carousearch.screening.store import SqliteScreeningStore
from carousearch.text_render import (
    render_agent_answer,
    render_eval_outcome,
    render_eval_prompts,
    render_eval_summary,
    render_listing_detail,
    render_listing_table,
    render_outreach_drafts,
    render_outreach_messages,
    render_planned_search,
    render_screened_table,
    render_search_summary,
    render_send_report,
)
from carousearch.web.app import DEFAULT_WEB_HOST, DEFAULT_WEB_PORT, WebSettings, build_web_services, create_app

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from carousearch.agent.result import AgentAnswer

ClientFactory = Callable[[RateLimiter], CarousellClient]
PriceResolverFactory = Callable[[], PriceResolver]
WebServer = Callable[..., None]  # uvicorn.run's shape: (app, host=..., port=...)
McpServe = Callable[..., None]  # mcp_server.serve's shape: (server, transport, port)
OutreachServiceFactory = Callable[[OutreachSettings, Path], OutreachService]
LoginBrowserFactory = Callable[[OutreachSettings, Path], LoginBrowser]
MESSAGE_STATUSES: tuple[MessageStatus, ...] = ("drafted", "approved", "sent", "failed", "skipped")

# Shorthands accepted by --condition in addition to the exact condition names.
CONDITION_GROUPS: dict[str, list[Condition]] = {
    "new": [Condition.BRAND_NEW],
    "used": [Condition.LIKE_NEW, Condition.LIGHTLY_USED, Condition.WELL_USED, Condition.HEAVILY_USED],
}

PLAN_FILE_NAME = "plan.json"  # what `ask --plan-only` saves in its run folder
DETAILS_PER_PROGRESS_LINE = 100  # `scrape` reports its progress this often

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE_ERROR = 2


@dataclass(frozen=True)
class ScreeningOptions:
    hide_multi_item: bool = False
    max_detail_fetches: int = DEFAULT_MAX_DETAIL_FETCHES


def main(
    argv: list[str] | None = None,
    client_factory: ClientFactory = create_carousell_client,
    price_resolver_factory: PriceResolverFactory | None = None,
    outreach_service_factory: OutreachServiceFactory | None = None,
    login_browser_factory: LoginBrowserFactory | None = None,
) -> int:
    """`price_resolver_factory` defaults to the resolver the worker model's key selects (build_price_resolver);
    the outreach factories default to the real service and browser (tests pass fakes)."""
    arguments = build_argument_parser().parse_args(argv)
    data_dir: Path = arguments.data_dir or default_data_dir()
    rate_limiter = RateLimiter(arguments.min_interval, arguments.jitter)
    try:
        if arguments.command == "search":
            request = search_request_from_arguments(arguments)
            if arguments.screen or arguments.hide_multi_item:
                options = screening_options_from_arguments(arguments)
                resolver = (price_resolver_factory or default_price_resolver)()
                with client_factory(rate_limiter) as client:
                    return run_screened_search_command(
                        client, request, resolver, options, arguments.json, data_dir, sys.stdout
                    )
            with client_factory(rate_limiter) as client:
                return run_search_command(client, request, arguments.json, data_dir, sys.stdout)
        if arguments.command == "listing":
            with client_factory(rate_limiter) as client:
                return run_listing_command(client, arguments.listing_id, arguments.json, data_dir, sys.stdout)
        if arguments.command == "harvest":
            request = search_request_from_arguments(arguments)
            limits = HarvestLimits(max_pages=arguments.max_pages, max_age_days=arguments.max_age_days)
            with client_factory(rate_limiter) as client:
                return run_harvest_command(client, request, limits, _reuse_window(arguments), data_dir, sys.stdout)
        if arguments.command == "scrape":
            category_id = arguments.category
            SearchRequest(category=category_id)  # rejects a category that is not a collection id, before any request
            detail_max_age = timedelta(hours=arguments.detail_max_age_hours)
            output_path = arguments.output or data_dir / SCRAPES_FOLDER_NAME / f"category-{category_id}.csv"
            with client_factory(rate_limiter) as client:
                return run_scrape_command(
                    client, category_id, detail_max_age, output_path, data_dir, sys.stdout, sys.stderr
                )
        if arguments.command == "analyze":
            spec = read_analysis_spec(arguments.spec)
            with client_factory(rate_limiter) as client:
                return run_analyze_command(client, spec, arguments.json, _reuse_window(arguments), data_dir, sys.stdout)
        if arguments.command == "track":
            tracker_spec = read_tracker_spec(arguments.spec, data_dir)
            settings = load_tracker_settings()
            if arguments.report_only:
                return run_track_report_command(tracker_spec, settings.model, arguments.json, data_dir, sys.stdout)
            return run_track_command(
                tracker_spec, settings, data_dir, client_factory, rate_limiter, arguments.json, sys.stdout, sys.stderr
            )
        if arguments.command == "canary":
            log_path = arguments.log_file or data_dir / CANARY_LOG_FILE_NAME
            with client_factory(rate_limiter) as client:
                return run_canary_command(client, arguments.min_listings, log_path, sys.stdout)
        if arguments.command == "capture-fixtures":
            with client_factory(rate_limiter) as client:
                return run_capture_command(client, rate_limiter, arguments.output_dir, sys.stdout)
        if arguments.command == "bot":
            return run_bot_command(load_telegram_settings(), client_factory, rate_limiter, data_dir, sys.stderr)
        if arguments.command == "whoami":
            return run_whoami_command(load_telegram_settings(), sys.stdout, sys.stderr)
        if arguments.command == "web":
            access = load_web_access_settings()
            if arguments.public:
                access = public_web_access(access, arguments.host)
            settings = WebSettings(
                data_dir=data_dir, screening=load_screening_settings(), agent=load_agent_settings(),
                outreach=load_outreach_settings(), access=access, tracker=load_tracker_settings(),
            )
            return run_web_command(settings, client_factory, rate_limiter, arguments.host, arguments.port)
        if arguments.command == "mcp":
            return run_mcp_command(data_dir, client_factory, rate_limiter, arguments.transport, arguments.port)
        if arguments.command == "ask":
            settings = agent_settings_from_arguments(load_agent_settings(), arguments)
            saved_plan = read_plan_file(arguments.plan_file) if arguments.plan_file else None
            return run_ask_command(
                arguments.prompt, settings, data_dir, client_factory, rate_limiter, arguments.json, sys.stdout,
                sys.stderr, plan_only=arguments.plan_only, saved_plan=saved_plan,
            )
        if arguments.command == "account":
            settings = load_outreach_settings()
            # The login window is always shown; the status check follows the display (OutreachSettings.headed).
            browser = (login_browser_factory or default_login_browser)(settings, data_dir)
            if arguments.account_command == "login":
                return run_account_login_command(browser, sys.stdout, sys.stderr)
            return run_account_status_command(browser, sys.stdout)
        if arguments.command == "outreach":
            return dispatch_outreach_command(arguments, data_dir, outreach_service_factory)
        if arguments.command == "eval":
            prompts = select_eval_prompts(load_eval_prompts(arguments.file), arguments.only)
            return run_eval_command(
                prompts, arguments.live, load_agent_settings(), data_dir, client_factory, rate_limiter, sys.stdout,
                sys.stderr,
            )
    except (ValidationError, ValueError) as error:
        print(f"error: {_describe_input_error(error)}", file=sys.stderr)
        return EXIT_USAGE_ERROR
    except CarousellError as error:
        print(f"error: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_FAILURE
    raise AssertionError(f"unhandled command {arguments.command!r}")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="carousearch", description="Search Carousell Singapore from the terminal.")
    parser.add_argument("--data-dir", type=Path, help="database and canary log folder (default ~/carousearch/data)")
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_SECONDS,
                        help="minimum seconds between Carousell requests (default %(default)s)")
    parser.add_argument("--jitter", type=float, default=DEFAULT_JITTER_SECONDS,
                        help="random +/- seconds added to the interval (default %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)

    search = commands.add_parser("search", help="run a search and print the listings")
    _add_search_filter_arguments(search)
    search.add_argument("--limit", type=int, default=20, help=f"listings per page, 1 to {MAX_PAGE_SIZE}")
    search.add_argument("--page-cursor", help="next_page value from a previous --json result")
    search.add_argument("--json", action="store_true", help="print the result as JSON")
    search.add_argument("--screen", action="store_true",
                        help="flag multi-item posts and look for your variant's price in their descriptions")
    search.add_argument("--hide-multi-item", action="store_true", help="leave out multi-item posts (implies --screen)")
    search.add_argument("--max-detail-fetches", type=int, default=DEFAULT_MAX_DETAIL_FETCHES,
                        help="with --screen: Carousell detail requests to make at most (default %(default)s)")

    listing = commands.add_parser("listing", help="show one listing's details")
    listing.add_argument("listing_id")
    listing.add_argument("--json", action="store_true", help="print the full ListingDetail, including raw")

    harvest_parser = commands.add_parser("harvest", help="pull every page of a search into the listings table")
    _add_search_filter_arguments(harvest_parser)
    harvest_parser.add_argument("--max-pages", type=int, default=10, help="pages to fetch at most (default %(default)s)")
    harvest_parser.add_argument("--max-age-days", type=int, help="with --sort recent: stop once listings are older than this")
    harvest_parser.add_argument("--no-reuse", action="store_true", help="scrape even if the same search ran recently")

    scrape = commands.add_parser(
        "scrape", help="pull every listing of one category, with its details, into the database and a CSV file"
    )
    scrape.add_argument("category", help="Carousell collection id, e.g. 5707")
    scrape.add_argument("--detail-max-age-hours", type=float, default=168,
                        help="do not fetch a listing again when its stored detail is younger than this "
                             "(default %(default)s)")
    scrape.add_argument("--output", type=Path, help="CSV file to write (default <data dir>/scrapes/category-<id>.csv)")

    analyze = commands.add_parser("analyze", help="harvest the searches in an analysis spec and print price statistics")
    analyze.add_argument("--spec", required=True, help="path to an AnalysisSpec JSON file, or - for stdin")
    analyze.add_argument("--json", action="store_true", help="print the full result as JSON")
    analyze.add_argument("--no-reuse", action="store_true", help="scrape even if the same searches ran recently")

    track = commands.add_parser("track", help="refresh a price tracker and print its price ranges")
    track.add_argument("--spec", required=True,
                       help="path to a TrackerSpec JSON file, or a tracker name for <data-dir>/trackers/<name>.json")
    track.add_argument("--json", action="store_true", help="print the report as JSON")
    track.add_argument("--report-only", action="store_true",
                       help="print the report from stored data: no Carousell request, no model call")

    canary = commands.add_parser("canary", help="health check for cron: exit 0 if Carousell access works")
    canary.add_argument("--min-listings", type=int, default=DEFAULT_MINIMUM_LISTINGS)
    canary.add_argument("--log-file", type=Path, help="default <data-dir>/canary.log")

    capture = commands.add_parser("capture-fixtures", help="(dev) refresh tests/fixtures from the live site")
    capture.add_argument("--output-dir", type=Path, default=Path("tests/fixtures"))

    commands.add_parser("bot", help="run the Telegram bot (needs TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_ID)")
    commands.add_parser("whoami", help="print the user ids of people who recently messaged the bot")

    web = commands.add_parser("web", help="run the local web app (http://localhost:8765 by default)")
    web.add_argument("--port", type=int, default=DEFAULT_WEB_PORT, help="default %(default)s")
    web.add_argument("--host", default=DEFAULT_WEB_HOST, help="default %(default)s (this machine only)")
    web.add_argument("--public", action="store_true",
                     help=f"public demo behind a tunnel: needs {WEB_PASSWORD_VARIABLE}, binds 127.0.0.1, and every "
                          "outreach send is a dry run")

    mcp = commands.add_parser("mcp", help="run the MCP server for agent hosts such as Claude Code (docs/MCP.md)")
    mcp.add_argument("--transport", choices=["stdio", "http"], default="stdio",
                     help="stdio for a host on this machine (default); http serves streamable HTTP at "
                          "http://127.0.0.1:PORT/mcp, e.g. behind a tunnel")
    mcp.add_argument("--port", type=int, default=DEFAULT_MCP_HTTP_PORT,
                     help="with --transport http (default %(default)s)")

    ask = commands.add_parser("ask", help="plan a search for a request with an AI agent, then carry the plan out")
    ask.add_argument("prompt", help='e.g. "a desk under S$200 with meet-up, one desk per post"')
    ask.add_argument("--json", action="store_true",
                     help="print the answer as JSON (AgentAnswer); with --plan-only, the plan (SearchPlan)")
    plan_options = ask.add_mutually_exclusive_group()
    plan_options.add_argument("--plan-only", action="store_true",
                              help="plan and print the plan, then stop (save it with --json > plan.json)")
    plan_options.add_argument("--plan-file", type=Path,
                              help="execute this saved or edited plan (SearchPlan JSON) instead of planning")

    evaluate = commands.add_parser("eval", help="list the cross-category eval prompts, or run each once with --live")
    evaluate.add_argument("--live", action="store_true",
                          help="run every prompt once for real: planner, Carousell and worker requests (costs money)")
    evaluate.add_argument("--file", type=Path, default=DEFAULT_EVAL_FILE, help="default evals/prompts.json")
    evaluate.add_argument("--only", action="append", default=[], metavar="NAME",
                          help="run only the prompt with this name (repeatable)")
    account = commands.add_parser("account", help="the Carousell account outreach sends from (docs/OUTREACH.md)")
    account_commands = account.add_subparsers(dest="account_command", required=True)
    account_commands.add_parser("login", help="open a browser window on Carousell's login page; you log in by hand")
    account_commands.add_parser("status", help="say whether the outreach browser profile is logged in")

    outreach = commands.add_parser("outreach", help="draft, review and send offer messages for a run's shortlist")
    outreach_commands = outreach.add_subparsers(dest="outreach_command", required=True)
    draft = outreach_commands.add_parser("draft", help="draft one offer message per listing a run kept")
    draft.add_argument("run_id", help="the run folder's name under data/runs, e.g. 20261027-092958-f1ec53")
    draft.add_argument("--below", type=int, required=True, help="offer this many percent below the asking price")
    draft.add_argument("--round-to", type=int, default=50, help="round the offer down to a multiple of this (SGD)")
    draft.add_argument("--limit", type=int, help="draft for at most this many listings")
    draft.add_argument("--note", default="", help="a hint for the drafter, e.g. \"I can collect this weekend\"")
    send = outreach_commands.add_parser("send", help="approve and send a run's drafts from your account")
    send.add_argument("run_id")
    which = send.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="every unsent draft of the run")
    which.add_argument("--ids", type=int, nargs="+", metavar="ID", help="only these drafts (ids from outreach draft)")
    send.add_argument("--dry-run", action="store_true", help="apply the policy and show the plan; send nothing")
    listing_messages = outreach_commands.add_parser("list", help="the messages drafted and sent, newest first")
    listing_messages.add_argument("--run", help="only this run's messages")
    listing_messages.add_argument("--status", choices=MESSAGE_STATUSES, help="only messages with this status")

    ask.add_argument(
        "--model", help=f"planner model, provider:model (default {AGENT_PLANNER_MODEL_VARIABLE} or {DEFAULT_PLANNER_MODEL})"
    )
    ask.add_argument(
        "--worker-model",
        help=f"worker model for the judge tools (default {AGENT_WORKER_MODEL_VARIABLE} or {DEFAULT_WORKER_MODEL})",
    )
    ask.add_argument("--max-photos", type=int, help="photos the agent may look at (default AGENT_MAX_PHOTOS or 15)")
    return parser


def _add_search_filter_arguments(parser: argparse.ArgumentParser) -> None:
    """The filter options shared by `search` and `harvest` (everything a SearchRequest holds except paging)."""
    parser.add_argument("query", nargs="?", help="search keywords")
    parser.add_argument("--category", help="Carousell collection id, e.g. 5707 for Mobile Phones")
    parser.add_argument("--price-min", type=float, help="minimum price in SGD")
    parser.add_argument("--price-max", type=float, help="maximum price in SGD")
    parser.add_argument("--condition", help="comma-separated: " + ", ".join(_condition_choices()))
    parser.add_argument("--deal-method", help="comma-separated: meetup, mailing")
    parser.add_argument("--buyer-protection", action="store_true", help="only Buyer Protection listings")
    parser.add_argument("--free-delivery", action="store_true", help="only listings with free delivery")
    parser.add_argument("--sort", choices=[order.value for order in SortOrder], default=SortOrder.BEST_MATCH.value)
    parser.add_argument("--field", action="append", default=[], metavar="KEY=VALUE",
                        help="category facet, e.g. mobile_storage=MOBILE_STORAGE_256_GB (repeatable)")


def _reuse_window(arguments: argparse.Namespace) -> timedelta | None:
    return None if arguments.no_reuse else DEFAULT_REUSE_WINDOW


# --- argument translation (pure) ---------------------------------------------


def search_request_from_arguments(arguments: argparse.Namespace) -> SearchRequest:
    return SearchRequest(
        query=arguments.query,
        category=arguments.category,
        price_min=arguments.price_min,
        price_max=arguments.price_max,
        conditions=parse_condition_names(arguments.condition or ""),
        deal_methods=parse_deal_methods(arguments.deal_method or ""),
        buyer_protection_only=arguments.buyer_protection,
        free_delivery_only=arguments.free_delivery,
        sort=SortOrder(arguments.sort),
        category_fields=parse_category_fields(arguments.field),
        # `harvest` has no paging options: it always starts at the first page and sets its own page size.
        page_size=getattr(arguments, "limit", MAX_PAGE_SIZE),
        page_cursor=getattr(arguments, "page_cursor", None),
    )


def agent_settings_from_arguments(settings: AgentSettings, arguments: argparse.Namespace) -> AgentSettings:
    """The settings with --model, --worker-model and --max-photos applied."""
    if arguments.max_photos is not None and arguments.max_photos < 0:
        raise ValueError("--max-photos must be 0 or more")
    budget = settings.budget
    if arguments.max_photos is not None:
        budget = replace(budget, max_photos=arguments.max_photos)
    return replace(
        settings,
        planner_model=parse_model_name(arguments.model or "", settings.planner_model),
        worker_model=parse_model_name(arguments.worker_model or "", settings.worker_model),
        budget=budget,
    )


def screening_options_from_arguments(arguments: argparse.Namespace) -> ScreeningOptions:
    if arguments.max_detail_fetches < 0:
        raise ValueError("--max-detail-fetches must be 0 or more")
    return ScreeningOptions(hide_multi_item=arguments.hide_multi_item, max_detail_fetches=arguments.max_detail_fetches)


def parse_condition_names(text: str) -> list[Condition]:
    """'used' -> the four used conditions; 'like-new,brand new' -> [LIKE_NEW, BRAND_NEW]."""
    conditions: list[Condition] = []
    for name in _split_names(text):
        if name in CONDITION_GROUPS:
            matched = CONDITION_GROUPS[name]
        elif name in {condition.value for condition in Condition}:
            matched = [Condition(name)]
        else:
            raise ValueError(f"unknown condition {name!r}; use one of: {', '.join(_condition_choices())}")
        conditions.extend(condition for condition in matched if condition not in conditions)
    return conditions


def parse_deal_methods(text: str) -> list[DealMethod]:
    methods: list[DealMethod] = []
    for name in _split_names(text):
        if name not in {method.value for method in DealMethod}:
            raise ValueError(f"unknown deal method {name!r}; use meetup or mailing")
        if DealMethod(name) not in methods:
            methods.append(DealMethod(name))
    return methods


def parse_category_fields(pairs: list[str]) -> dict[str, str | list[str]]:
    """['a=1', 'a=2', 'b=3'] -> {'a': ['1', '2'], 'b': '3'}."""
    values_by_field: dict[str, list[str]] = {}
    for pair in pairs:
        field_name, separator, value = pair.partition("=")
        if not separator or not field_name.strip() or not value.strip():
            raise ValueError(f"--field expects KEY=VALUE, got {pair!r}")
        values_by_field.setdefault(field_name.strip(), []).append(value.strip())
    return {name: values[0] if len(values) == 1 else values for name, values in values_by_field.items()}


def _split_names(text: str) -> list[str]:
    return [part.strip().lower().replace("-", "_").replace(" ", "_") for part in text.split(",") if part.strip()]


def _condition_choices() -> list[str]:
    return [condition.value for condition in Condition] + list(CONDITION_GROUPS)


def _describe_input_error(error: ValidationError | ValueError) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in problem['loc']) or 'search'}: {problem['msg']}" for problem in error.errors()
        )
    return str(error)


# --- commands ------------------------------------------------------------------


def run_search_command(
    client: CarousellClient, request: SearchRequest, as_json: bool, data_dir: Path, output: TextIO
) -> int:
    result = client.search(request)
    listings = result.listings[: request.page_size]
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        storage.record_seen_listings(connection, listings, datetime.now(UTC))
    if as_json:
        shown = result.model_copy(update={"listings": listings})
        print(shown.model_dump_json(indent=2, exclude={"listings": {"__all__": {"raw"}}}), file=output)
    else:
        print(render_listing_table(listings), file=output)
        print(render_search_summary(result, len(listings)), file=output)
    return EXIT_OK


def run_screened_search_command(
    client: CarousellClient,
    request: SearchRequest,
    resolver: PriceResolver,
    options: ScreeningOptions,
    as_json: bool,
    data_dir: Path,
    output: TextIO,
) -> int:
    result = client.search(request)
    listings = result.listings[: request.page_size]
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        services = ScreeningServices(
            client=client,
            store=SqliteScreeningStore(connection),
            resolver=resolver,
            clock=_now,
            max_detail_fetches=options.max_detail_fetches,
        )
        screened = screen_listings(listings, request, services)
        shown = [item for item in screened if not (options.hide_multi_item and item.is_multi_item)]
        storage.record_seen_listings(connection, [item.listing for item in shown], _now())
    if as_json:
        print(render_screened_json(result, shown), file=output)
    else:
        print(render_screened_table(shown), file=output)
        print(render_search_summary(result, len(shown)), file=output)
        print(describe_screening(screened, len(screened) - len(shown), price_reader(resolver), options), file=output)
    return EXIT_OK


def render_screened_json(result: SearchResult, screened: list[ScreenedListing]) -> str:
    """Like `search --json`, with each listing as a ScreenedListing (raw Carousell objects left out)."""
    payload = {
        "screened_listings": [
            item.model_dump(mode="json", exclude={"listing": {"raw"}, "detail": {"raw"}}) for item in screened
        ],
        "total": result.total,
        "total_display": result.total_display,
        "next_page": result.next_page,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def price_reader(resolver: PriceResolver) -> str | None:
    """Who reads descriptions for prices: the worker model's name, or None when price resolution is off."""
    if isinstance(resolver, NoopPriceResolver):
        return None
    return resolver.model_name if isinstance(resolver, ModelPriceResolver) else "the price resolver"


def describe_screening(
    screened: list[ScreenedListing], hidden_count: int, price_reader: str | None, options: ScreeningOptions
) -> str:
    """One line, e.g. 'Screening: 6 of 20 multi-item (6 hidden); 8 descriptions checked (detail budget 10); ...'.
    `price_reader` names who reads descriptions for prices, None when price resolution is off."""
    multi_item_count = sum(item.is_multi_item for item in screened)
    checked_count = sum(item.detail is not None for item in screened)
    hidden = f" ({hidden_count} hidden)" if hidden_count else ""
    descriptions = "description" if checked_count == 1 else "descriptions"
    resolution = (
        f"your variant's price read from the description by {price_reader}"
        if price_reader
        else "price resolution off (no API key for the worker model), so YOUR PRICE is the listed price"
    )
    return (
        f"Screening: {multi_item_count} of {len(screened)} multi-item{hidden}; {checked_count} {descriptions} checked "
        f"(detail budget {options.max_detail_fetches}); {resolution}."
    )


def default_price_resolver() -> PriceResolver:
    return build_price_resolver(load_screening_settings())


def run_listing_command(client: CarousellClient, listing_id: str, as_json: bool, data_dir: Path, output: TextIO) -> int:
    detail = client.get_listing(listing_id)
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        storage.cache_listing_detail(connection, detail, datetime.now(UTC))
    print(detail.model_dump_json(indent=2) if as_json else render_listing_detail(detail), file=output)
    return EXIT_OK


def read_analysis_spec(spec_argument: str) -> AnalysisSpec:
    """An AnalysisSpec from a JSON file path, or from stdin when the argument is '-'."""
    if spec_argument == "-":
        text = sys.stdin.read()
    else:
        try:
            text = Path(spec_argument).read_text(encoding="utf-8")
        except OSError as error:
            raise ValueError(f"could not read the analysis spec: {error}") from error
    # Malformed JSON also surfaces as a ValidationError, which main() reports as a usage error.
    return AnalysisSpec.model_validate_json(text)


def run_harvest_command(
    client: CarousellClient,
    request: SearchRequest,
    limits: HarvestLimits,
    reuse_within: timedelta | None,
    data_dir: Path,
    output: TextIO,
) -> int:
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        outcome = harvest(client, connection, request, limits, _now, reuse_within)
    print(describe_harvest_outcome(outcome), file=output)
    return EXIT_OK


def run_scrape_command(
    client: CarousellClient,
    category_id: str,
    detail_max_age: timedelta,
    output_path: Path,
    data_dir: Path,
    output: TextIO,
    errors: TextIO,
) -> int:
    """Scrape the category, print the report and write two CSV files: every watched listing, and beside it this run's
    changes. Progress goes to `errors`: one line when the ids are in, then one per 100 details."""

    def print_progress(handled: int, total: int) -> None:
        if handled == 1:
            print(f"{total:,} listings to check; fetching their pages", file=errors)
        if handled % DETAILS_PER_PROGRESS_LINE == 0:
            print(f"{handled:,} of {total:,} details done", file=errors)

    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        scrape = scrape_category(client, connection, category_id, detail_max_age, _now, print_progress)
        listings = storage.load_watched_listing_details(connection, category_id)
    changes_path = output_path.with_name(f"{output_path.stem}-changes.csv")
    print(render_scrape_report(scrape), file=output)
    write_listings_csv(output_path, listings)
    print(f"Wrote {len(listings):,} listings to {output_path}", file=output)
    write_changes_csv(changes_path, scrape.events, listings)
    print(f"Wrote {len(scrape.events):,} changes to {changes_path}", file=output)
    return EXIT_OK


def run_analyze_command(
    client: CarousellClient,
    spec: AnalysisSpec,
    as_json: bool,
    reuse_within: timedelta | None,
    data_dir: Path,
    output: TextIO,
) -> int:
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        run_ids: list[int] = []
        listing_ids: dict[str, None] = {}  # insertion-ordered set: the union of the runs, first occurrence wins
        for request in spec.searches:
            outcome = harvest(client, connection, request, spec.limits, _now, reuse_within)
            if not as_json:
                print(describe_harvest_outcome(outcome), file=output)
            run_ids.append(outcome.run_id)
            listing_ids.update(dict.fromkeys(outcome.listing_ids))
        rows = storage.load_listing_rows(connection, list(listing_ids))
    result = analyse(spec, rows, run_ids, _now())
    print(render_analysis_json(result) if as_json else render_analysis_text(result), file=output)
    return EXIT_OK


def describe_harvest_outcome(outcome: HarvestOutcome) -> str:
    """One line, e.g. 'run 12: 212 listings, 5 pages, stopped: max_pages (37 new, 4 changed)'."""
    pages = f"{outcome.pages_fetched} page{'s' if outcome.pages_fetched != 1 else ''}"
    head = f"{'reused run' if outcome.reused else 'run'} {outcome.run_id}: {len(outcome.listing_ids)} listings, {pages}"
    line = f"{head}, stopped: {outcome.stop_reason.value}"
    if outcome.summary is not None:
        line += f" ({len(outcome.summary.new_ids)} new, {len(outcome.summary.changed_ids)} changed)"
    return line


def read_tracker_spec(spec_argument: str, data_dir: Path) -> TrackerSpec:
    """A TrackerSpec from a JSON file path, or from <data dir>/trackers/<name>.json for a bare name (no .json), whose
    spec must then have that name, as /prices/<name> finds it. A mismatch raises ValueError (exit 2)."""
    if spec_argument.endswith(".json"):
        return load_tracker_spec(Path(spec_argument))
    spec = load_tracker_spec(data_dir / TRACKERS_DIR_NAME / f"{spec_argument}.json")
    if spec.name != spec_argument:
        raise ValueError(
            f"the tracker spec {spec_argument}.json is named {spec.name!r}; its file must be named {spec.name}.json"
        )
    return spec


def run_track_command(
    spec: TrackerSpec,
    settings: TrackerSettings,
    data_dir: Path,
    client_factory: ClientFactory,
    rate_limiter: RateLimiter,
    as_json: bool,
    output: TextIO,
    errors: TextIO,
    extractor: FactExtractor | None = None,
) -> int:
    """Refresh the tracker (harvest, read new or changed listings with the tracker's model), store its price statistics
    and write them to <data dir>/statistics/<tracker name>.csv, then print the refresh line, the report, the model's
    cost and the file's path (or the report JSON). `extractor` replaces the model (tests); without it, the model's
    provider key must be set."""
    missing_key = settings.missing_key_variable()
    if extractor is None and missing_key:
        print(describe_missing_tracker_key(settings.model, missing_key), file=errors)
        return EXIT_USAGE_ERROR
    # Imported here so the other commands do not pay for Pydantic AI.
    import pydantic_ai
    from pydantic_ai.exceptions import UserError

    from carousearch.agent.cost import UsageLedger, format_cost_line
    from carousearch.agent.worker import WorkerJudge
    from carousearch.language_models import build_model

    pydantic_ai.BANNER_ENABLED = False  # this command owns its output
    ledger = UsageLedger()
    try:
        worker = extractor or WorkerJudge(build_model(settings.model, settings.keys), settings.model, ledger)
        with (
            client_factory(rate_limiter) as client,
            closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection,
        ):
            refresh = asyncio.run(refresh_tracker(client, connection, spec, worker, _now))
            tracked = load_tracked_listings(connection, spec, fields_key(spec.fields, worker.model_name))
            now = _now()
            statistics = group_statistics(spec, tracked)
            storage.save_price_statistics(connection, spec.name, now, statistics)
    except UserError as error:  # e.g. a provider Pydantic AI does not know
        print(f"error: {error}", file=errors)
        return EXIT_USAGE_ERROR
    statistics_path = data_dir / STATISTICS_FOLDER_NAME / f"{spec.name}.csv"
    write_statistics_csv(statistics_path, spec, now, statistics)
    report = price_range_report(spec, tracked, now)
    if as_json:
        print(render_price_ranges_json(report), file=output)
        return EXIT_OK
    print(describe_tracker_refresh(refresh), file=output)
    print(render_price_ranges_text(report), file=output)
    print(format_cost_line(ledger.report()), file=output)
    print(f"Wrote {len(statistics)} price statistics groups to {statistics_path}", file=output)
    return EXIT_OK


def run_track_report_command(spec: TrackerSpec, model_name: str, as_json: bool, data_dir: Path, output: TextIO) -> int:
    """Print the tracker's report from stored data only: no Carousell request, no model call, no key needed.
    `model_name` is the tracker's model, which the stored facts are keyed by."""
    with closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as connection:
        tracked = load_tracked_listings(connection, spec, fields_key(spec.fields, model_name))
    report = price_range_report(spec, tracked, _now())
    print(render_price_ranges_json(report) if as_json else render_price_ranges_text(report), file=output)
    return EXIT_OK


def describe_missing_tracker_key(model: str, variable: str) -> str:
    return (
        f"error: {variable} not set; the model {model} needs it. Add it to {DEFAULT_ENV_FILE} or the environment, "
        f"or choose another model with {TRACKER_MODEL_VARIABLE}."
    )


def _now() -> datetime:
    return datetime.now(UTC)


def run_canary_command(client: CarousellClient, minimum_listings: int, log_path: Path, output: TextIO) -> int:
    started = time.monotonic()
    try:
        outcome = run_canary(client, minimum_listings)
    except Exception as error:  # noqa: BLE001 - a cron health check must always log a line, even on a bug
        outcome = CanaryOutcome(False, f"unexpected {type(error).__name__}: {error}")
    line = format_canary_log_line(outcome, datetime.now(UTC).astimezone(), time.monotonic() - started)
    append_canary_log(log_path, line)
    print(line, file=output)
    return EXIT_OK if outcome.succeeded else EXIT_FAILURE


def run_capture_command(client: CarousellClient, rate_limiter: RateLimiter, output_dir: Path, output: TextIO) -> int:
    if not output_dir.is_dir():
        raise ValueError(f"{output_dir} does not exist; run from the project root or pass --output-dir")
    with httpx.Client(timeout=20.0) as bot_http_client:
        report = capture_fixtures(client, bot_http_client, rate_limiter, output_dir)
    for path in report.written_files:
        print(f"wrote {path} ({path.stat().st_size:,} bytes)", file=output)
    for warning in report.warnings:
        print(f"warning: {warning}", file=output)
    return EXIT_OK


def run_bot_command(
    settings: TelegramSettings, client_factory: ClientFactory, rate_limiter: RateLimiter, data_dir: Path, errors: TextIO
) -> int:
    missing = settings.missing_variables()
    if missing:
        print(describe_missing_bot_settings(missing), file=errors)
        return EXIT_USAGE_ERROR
    with (
        client_factory(rate_limiter) as client,
        closing(storage.open_database(data_dir / DATABASE_FILE_NAME)) as database,
    ):
        run_polling(settings, create_bot_services(client, database, settings.owner_user_id))
    return EXIT_OK


def describe_missing_bot_settings(missing_variables: list[str]) -> str:
    lines = [
        f"error: {' and '.join(missing_variables)} not set.",
        f"Copy .env.example to {DEFAULT_ENV_FILE} and fill it in (README: 'Running the Telegram bot').",
    ]
    if TELEGRAM_OWNER_ID_VARIABLE in missing_variables:
        lines.append(
            "To find your user id: message @userinfobot in Telegram, or send /start to your bot and run `carousearch whoami`."
        )
    return "\n".join(lines)


def public_web_access(access: WebAccessSettings, host: str) -> WebAccessSettings:
    """The settings for `web --public`: a password is required, the app stays on 127.0.0.1 (the tunnel connects
    locally) and public-demo mode is on. Raises ValueError, with what to fix, otherwise."""
    if not access.password:
        raise ValueError(f"--public needs {WEB_PASSWORD_VARIABLE} set (in .env or the environment) so the page asks "
                         "for a password")
    if host != DEFAULT_WEB_HOST:
        raise ValueError(f"--public binds {DEFAULT_WEB_HOST} only (the tunnel connects locally); drop --host {host}")
    return replace(access, public_demo=True)


def run_web_command(
    settings: WebSettings,
    client_factory: ClientFactory,
    rate_limiter: RateLimiter,
    host: str,
    port: int,
    serve: WebServer = uvicorn.run,
) -> int:
    """Serve the web app until Ctrl+C. Its Carousell client and database open when the server starts."""
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    app = create_app(settings, services_factory=lambda: build_web_services(settings, client_factory(rate_limiter)))
    if settings.access.password:
        logging.getLogger(__name__).info(
            "Password gate on (username %s)%s", settings.access.username,
            "; public demo: outreach sends are dry runs" if settings.access.public_demo else "",
        )
    serve(app, host=host, port=port)
    return EXIT_OK


def run_mcp_command(
    data_dir: Path,
    client_factory: ClientFactory,
    rate_limiter: RateLimiter,
    transport: str,
    port: int,
    serve: McpServe | None = None,
) -> int:
    """Serve the MCP server until the host disconnects (stdio) or Ctrl+C (http). No Carousell request is made
    until a tool is called. Logs go to stderr, because with stdio, stdout carries the protocol."""
    # Imported here so the other commands do not pay the MCP SDK's import time (about half a second).
    from carousearch import mcp_server

    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    with (
        client_factory(rate_limiter) as client,
        # The SDK runs tools in worker threads; McpServices.lock lets only one use the connection at a time.
        closing(storage.open_database(data_dir / DATABASE_FILE_NAME, check_same_thread=False)) as database,
    ):
        services = mcp_server.McpServices(carousell=client, detail_cache=SqliteScreeningStore(database))
        run_server = serve if serve is not None else mcp_server.serve
        run_server(mcp_server.build_server(services), transport, port)
    return EXIT_OK


def run_ask_command(
    prompt: str,
    settings: AgentSettings,
    data_dir: Path,
    client_factory: ClientFactory,
    rate_limiter: RateLimiter,
    as_json: bool,
    output: TextIO,
    errors: TextIO,
    model: "Model | None" = None,
    worker_model: "Model | None" = None,
    *,
    plan_only: bool = False,
    saved_plan: SearchPlan | None = None,
    knowledge_dir: Path | None = DEFAULT_KNOWLEDGE_DIR,
) -> int:
    """Plan the request and carry the plan out, then print the trace, plan, kept, dropped, review, notes and cost
    (or the AgentAnswer JSON). `plan_only` stops after planning, prints the plan (JSON: the SearchPlan alone) and
    saves it as plan.json in the run folder, to edit and pass back; `saved_plan` skips planning. The owner's notes come from `knowledge_dir`. `model` and
    `worker_model` replace the planner and worker the settings name (tests); without them, the providers' API keys
    must be set. The run's files go to <data dir>/runs/<time>-<id>/."""
    missing_key = settings.missing_key_variable()
    missing_key_model = settings.missing_key_model()
    if (model is None or worker_model is None) and missing_key and missing_key_model:
        print(describe_missing_agent_key(missing_key_model, missing_key), file=errors)
        return EXIT_USAGE_ERROR
    # Imported here so the other commands do not pay for Pydantic AI and the MCP SDK.
    import pydantic_ai
    from pydantic_ai.exceptions import AgentRunError, UserError

    from carousearch.agent.judge_cache import SqliteJudgementCache
    from carousearch.agent.local_tools import LocalToolServices
    from carousearch.agent.planning import PlanningOutcome, plan_prompt_sync
    from carousearch.agent.run_directory import new_run_directory
    from carousearch.agent.run_prompt import execute_plan_sync, run_prompt_sync
    from carousearch.mcp_server import McpServices

    pydantic_ai.BANNER_ENABLED = False  # this command owns its output
    # Building the MCP server turns on INFO logging (every HTTP request) unless logging is already set up; keep the
    # terminal to the answer, with warnings and errors on stderr.
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.WARNING)
    with (
        client_factory(rate_limiter) as client,
        # The MCP SDK runs tools in worker threads; McpServices.lock lets only one use the connection at a time.
        closing(storage.open_database(data_dir / DATABASE_FILE_NAME, check_same_thread=False)) as database,
    ):
        services = McpServices(carousell=client, detail_cache=SqliteScreeningStore(database))
        local = LocalToolServices(
            run_directory=new_run_directory(data_dir, _now()),
            judgement_cache=SqliteJudgementCache(database),
            worker_model=worker_model,
        )
        knowledge = load_notes(knowledge_dir)
        try:
            if plan_only:
                planning = plan_prompt_sync(
                    prompt, services, settings, model, run_directory=local.run_directory, knowledge=knowledge
                )
                plan_file = local.run_directory / PLAN_FILE_NAME
                plan_file.write_text(planning.plan.model_dump_json(indent=2), encoding="utf-8")
                if as_json:
                    print(planning.plan.model_dump_json(indent=2), file=output)
                else:
                    print(render_planned_search(planning.plan, planning.tool_trace, planning.usage), file=output)
                    saved_line = f"\nPlan saved to {plan_file}; edit it if you like, then run it with --plan-file."
                    print(saved_line, file=output)
                return EXIT_OK
            if saved_plan is not None:
                planning = PlanningOutcome.from_plan(saved_plan)
                answer = execute_plan_sync(
                    planning, prompt, services, settings, model, local=local, knowledge=knowledge
                )
            else:
                answer = run_prompt_sync(prompt, services, settings, model, local=local, knowledge=knowledge)
        except UserError as error:  # e.g. a provider Pydantic AI does not know
            print(f"error: {error}", file=errors)
            return EXIT_USAGE_ERROR
        except AgentRunError as error:  # the model API failed (key refused, rate limit) or misbehaved
            print(f"error: the agent run failed: {type(error).__name__}: {error}", file=errors)
            return EXIT_FAILURE
    print(answer.model_dump_json(indent=2) if as_json else render_agent_answer(answer), file=output)
    return EXIT_OK


def read_plan_file(path: Path) -> SearchPlan:
    """A saved plan; an unreadable file raises ValueError and an invalid plan ValidationError (both exit 2)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"cannot read the plan file {path}: {error.strerror}") from error
    return SearchPlan.model_validate_json(text)


def select_eval_prompts(prompts: list[EvalPrompt], names: list[str]) -> list[EvalPrompt]:
    """The prompts named in `names` (all of them when empty); an unknown name raises ValueError."""
    unknown = sorted(set(names) - {prompt.name for prompt in prompts})
    if unknown:
        raise ValueError(f"no eval prompt named {', '.join(unknown)}")
    return [prompt for prompt in prompts if not names or prompt.name in names]


def run_eval_command(
    prompts: list[EvalPrompt],
    live: bool,
    settings: AgentSettings,
    data_dir: Path,
    client_factory: ClientFactory,
    rate_limiter: RateLimiter,
    output: TextIO,
    errors: TextIO,
    model: "Model | None" = None,
    worker_model: "Model | None" = None,
    knowledge_dir: Path | None = DEFAULT_KNOWLEDGE_DIR,
) -> int:
    """Without `live`, list the prompts and their checks (no request). With it, run each prompt once through the
    two-phase agent, print each result as it finishes, then a summary table with the total cost, and write
    <data dir>/evals/<UTC time>.json. Stops early if Carousell blocks. Exit 1 when a prompt gave no answer."""
    if not live:
        print(render_eval_prompts(prompts), file=output)
        return EXIT_OK
    missing_key = settings.missing_key_variable()
    missing_key_model = settings.missing_key_model()
    if (model is None or worker_model is None) and missing_key and missing_key_model:
        print(describe_missing_agent_key(missing_key_model, missing_key), file=errors)
        return EXIT_USAGE_ERROR
    import pydantic_ai

    from carousearch.agent.judge_cache import SqliteJudgementCache
    from carousearch.agent.local_tools import LocalToolServices
    from carousearch.agent.run_directory import new_run_directory
    from carousearch.agent.run_prompt import run_prompt_sync
    from carousearch.mcp_server import McpServices

    pydantic_ai.BANNER_ENABLED = False
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.WARNING)
    started = _now()
    knowledge = load_notes(knowledge_dir)
    with (
        client_factory(rate_limiter) as client,
        closing(storage.open_database(data_dir / DATABASE_FILE_NAME, check_same_thread=False)) as database,
    ):
        watched = BlockWatch(client)
        services = McpServices(carousell=watched, detail_cache=SqliteScreeningStore(database))
        judgement_cache = SqliteJudgementCache(database)

        def run_one(prompt: EvalPrompt) -> "AgentAnswer":
            local = LocalToolServices(
                run_directory=new_run_directory(data_dir, _now()), judgement_cache=judgement_cache,
                worker_model=worker_model,
            )
            return run_prompt_sync(prompt.prompt, services, settings, model, local=local, knowledge=knowledge)

        def show(outcome: EvalOutcome) -> None:
            print(render_eval_outcome(outcome) + "\n", file=output, flush=True)

        outcomes = run_eval_prompts(prompts, run_one, should_stop=lambda: watched.blocked, on_outcome=show)
    print(render_eval_summary(outcomes), file=output)
    report_path = write_eval_report(data_dir, started, [outcome_summary(outcome) for outcome in outcomes])
    print(f"Report: {report_path}", file=output)
    return EXIT_OK if all(outcome.answer is not None for outcome in outcomes) else EXIT_FAILURE


def write_eval_report(data_dir: Path, started: datetime, summaries: list[dict]) -> Path:
    path = data_dir / "evals" / f"{started.astimezone(UTC):%Y%m%d-%H%M%S}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def describe_missing_agent_key(model: str, variable: str) -> str:
    return (
        f"error: {variable} not set; the model {model} needs it.\n"
        f"Add it to {DEFAULT_ENV_FILE} or the environment, or choose other models with --model and --worker-model "
        f"or {AGENT_PLANNER_MODEL_VARIABLE} and {AGENT_WORKER_MODEL_VARIABLE} (README: 'Ask the agent')."
    )


# --- account and outreach ------------------------------------------------------------------------------------------


def default_login_browser(settings: OutreachSettings, data_dir: Path) -> LoginBrowser:
    return build_browser(settings, data_dir)


def default_outreach_service(settings: OutreachSettings, data_dir: Path) -> OutreachService:
    return build_outreach_service(settings, data_dir, _now)


def run_account_login_command(
    browser: LoginBrowser,
    output: TextIO,
    errors: TextIO,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Open the login page in the profile's window and wait until the owner has logged in by hand."""
    minutes = LOGIN_TIMEOUT_SECONDS // 60
    print(f"Log in to Carousell by hand in the browser window (waiting up to {minutes} minutes)...", file=output, flush=True)
    try:
        status = wait_for_login(browser, monotonic, sleep)
    except BrowserError as error:
        print(f"error: the browser stopped before the login was confirmed: {error}", file=errors)
        return EXIT_FAILURE
    finally:
        browser.close()
    print(status.detail, file=output)
    return EXIT_OK if status.logged_in else EXIT_FAILURE


def run_account_status_command(browser: LoginBrowser, output: TextIO) -> int:
    """Exit 0 when the profile is logged in; otherwise say why not and exit 1."""
    try:
        status = browser.status()
    finally:
        browser.close()
    print(status.detail, file=output)
    return EXIT_OK if status.logged_in and not status.blocked else EXIT_FAILURE


def dispatch_outreach_command(
    arguments: argparse.Namespace, data_dir: Path, service_factory: OutreachServiceFactory | None
) -> int:
    settings = load_outreach_settings()
    if arguments.outreach_command == "draft" and service_factory is None and settings.missing_key_variable():
        print(describe_missing_agent_key(settings.draft_model, settings.missing_key_variable() or ""), file=sys.stderr)
        return EXIT_USAGE_ERROR
    service = (service_factory or default_outreach_service)(settings, data_dir)
    try:
        if arguments.outreach_command == "draft":
            rule = OfferRule(
                percent_below_asking=arguments.below, round_to=arguments.round_to, note_to_drafter=arguments.note
            )
            return run_outreach_draft_command(service, arguments.run_id, rule, arguments.limit, sys.stdout, sys.stderr)
        if arguments.outreach_command == "send":
            message_ids = None if arguments.all else arguments.ids
            return run_outreach_send_command(service, arguments.run_id, message_ids, arguments.dry_run, sys.stdout)
        statuses = (arguments.status,) if arguments.status else ()
        return run_outreach_list_command(service, arguments.run, statuses, sys.stdout)
    finally:
        service.store.close()


def run_outreach_draft_command(
    service: OutreachService, run_id: str, rule: OfferRule, limit: int | None, output: TextIO, errors: TextIO
) -> int:
    """Draft and print the run's messages; nothing is sent."""
    import pydantic_ai
    from pydantic_ai.exceptions import AgentRunError, UserError

    pydantic_ai.BANNER_ENABLED = False  # this command owns its output

    if limit is not None and limit < 1:
        raise ValueError("--limit must be 1 or more")
    try:
        batch = asyncio.run(service.draft_for_run(run_id, rule, limit))
    except UserError as error:
        print(f"error: {error}", file=errors)
        return EXIT_USAGE_ERROR
    except AgentRunError as error:
        print(f"error: drafting failed: {type(error).__name__}: {error}", file=errors)
        return EXIT_FAILURE
    print(render_outreach_drafts(batch), file=output)
    print(f"\nNothing was sent. Review, then: carousearch outreach send {run_id} --all [--dry-run]", file=output)
    return EXIT_OK


def run_outreach_send_command(
    service: OutreachService, run_id: str, message_ids: list[int] | None, dry_run: bool, output: TextIO
) -> int:
    """Approve and send (or, with `dry_run`, only rehearse) the run's drafts, printing progress as it happens."""
    unsent = service.store.list_for_run(run_id, ("drafted", "approved"))
    if message_ids is not None:
        unknown = sorted(set(message_ids) - {message.id for message in unsent})
        if unknown:
            raise ValueError(f"no unsent draft of run {run_id} has the id {', '.join(map(str, unknown))}")
    if not unsent:
        print(f"Run {run_id} has no unsent drafts. Draft some first: carousearch outreach draft {run_id} --below 25",
              file=output)
        return EXIT_OK

    def show(event: ProgressEvent) -> None:
        if event.kind != "finished":
            print(event.text, file=output, flush=True)

    report = service.approve_and_send(run_id, message_ids, dry_run, on_progress=show)
    print(render_send_report(report), file=output)
    return EXIT_FAILURE if report.failed or report.aborted else EXIT_OK


def run_outreach_list_command(
    service: OutreachService, run_id: str | None, statuses: tuple[MessageStatus, ...], output: TextIO
) -> int:
    if run_id:
        messages = list(reversed(service.store.list_for_run(run_id, statuses)))
    else:
        messages = service.store.list_recent(statuses=statuses)
    print(render_outreach_messages(messages), file=output)
    return EXIT_OK


def run_whoami_command(settings: TelegramSettings, output: TextIO, errors: TextIO) -> int:
    if not settings.bot_token:
        print(describe_missing_bot_settings([TELEGRAM_BOT_TOKEN_VARIABLE]), file=errors)
        return EXIT_USAGE_ERROR
    try:
        sender_lines = asyncio.run(fetch_recent_senders(settings.bot_token))
    except TelegramError as error:
        print(f"error: Telegram refused the request: {error}", file=errors)
        return EXIT_FAILURE
    if not sender_lines:
        print("No recent messages. Send /start to your bot in Telegram, then run this again.", file=output)
    else:
        print("User id     Name (people who messaged the bot in the last 24 hours)", file=output)
        for line in sender_lines:
            print(line, file=output)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
