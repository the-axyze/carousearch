# Price tracker: build plan

Written 2026-12-01 on branch `feature/price-tracker` (from `feature/outreach`). This is the binding plan for the build. Do the steps in order. When a step does not fit the code, stop and report; do not work around it.

## 1. What it is

The owner and a friend want the range of asking prices for one motorcycle model, split by the things that move its price: the variant (for example V2, V3, V4) and the month the COE expires. Those are not structured fields on Carousell. They sit in each listing's description in many formats, so a model has to read every listing once.

A **tracker spec** (one JSON file per tracked model) names the searches, the fields to read from each listing, which listings to keep and how to group them. `carousearch track` harvests the searches, fetches the page of each listing it has not read yet, has the worker model fill the fields, stores them, and prints price ranges per group. A read-only `/prices` page in the web app shows the same report from stored data.

Checked live on 2026-12-01 (20 sampled listings from a 134-listing harvest of "yamaha r15", category 7100): no listing had a structured COE field, 3 stated the COE month in the title and 18 in the description; about 1 in 8 listings was not one bike at its full price (deposit prices, several bikes in one post, wanted ads, rentals).

## 2. Rules for this build

- Code rules, testing rules, git rules and hard constraints: `CLAUDE.md` in the repo root. Read it first.
- **No item knowledge in code.** No module, prompt text, test of model-facing text or route may name a kind of item, a brand, or a term such as COE. Item knowledge lives only in the spec file. The example spec under `docs/examples/` may name the item, as `analysis_spec.example.json` does.
- **No live requests.** The builder never reaches carousell.sg or a model provider. Every test uses `FakeCarousell`, fixtures and a fake extractor. Step 11 (the live run) is the orchestrator's.
- **Reuse.** `FieldSpec`, `coerce_value`, `EXTRACTION_INSTRUCTIONS`, `listing_text_block` and `WorkerJudge.extract_fields` (`agent/extraction.py`, `agent/worker.py`) already do typed field reading. `harvest`, `price_stats` and `storage.upsert_listings` already do collection and statistics. Do not write second versions.
- **Tests.** Run only the test file of the step while building; run the whole suite once, at step 10. One test process at a time (the owner's machine is WSL with little memory).
- **Commits.** One commit per step, in order, as the owner (`git -c user.name=moses1998lee -c user.email=moses1998lee@gmail.com commit`). Subject under 72 characters, imperative. Body: why the part is needed, what it includes, any nuance that could confuse a reader. No trailers of any kind. Do not push.

## 3. Data flow

```
data/trackers/<name>.json ──> TrackerSpec (market/tracker_spec.py)
                                   │
carousearch track ──> refresh_tracker (market/tracker.py, I/O)
                          │ 1. harvest(each search)            -> listings, harvest_runs      (existing)
                          │ 2. listings_needing_facts(...)     -> listing ids to read         (market/facts.py, pure)
                          │ 3. client.get_listing(id)          -> listing_detail_cache        (existing client and cache)
                          │ 4. extractor.extract_fields(...)   -> typed_facts(...)            (worker model; facts.py)
                          │ 5. storage.save_listing_facts(...) -> listing_facts               (new table)
                          ▼
              load_tracked_listings (market/tracker.py) ──> price_range_report (market/price_ranges.py, pure)
                          │                                          │
                 GET /prices/<name> (web/price_routes.py)   render text or JSON (market/price_range_render.py)
```

Pure logic: `tracker_spec.py` (except its two file-reading functions), `facts.py`, `price_ranges.py`, `price_range_render.py`, `web/price_view_models.py`. I/O: `storage.py`, `tracker.py`, `cli.py`, `web/price_routes.py`.

## 4. Data models and their owners

| Model | Module | Kind |
|---|---|---|
| `TrackerSpec`, `KeepRule` | `market/tracker_spec.py` | Pydantic, `extra="forbid"` |
| `ListingFacts` | `storage.py` | frozen dataclass, next to `ListingRow` |
| `FactExtractor`, `TrackerRefresh` | `market/tracker.py` | Protocol; frozen dataclass |
| `TrackedListing`, `PriceRange`, `PriceRangeSection`, `PriceRangeReport` | `market/price_ranges.py` | frozen dataclasses |
| view models for the two pages | `web/price_view_models.py` | frozen dataclasses |

## 5. Steps

### Step 1. Tracker spec

- **Files:** new `src/carousearch/market/tracker_spec.py`, new `tests/test_tracker_spec.py`, new `docs/examples/price_tracker.example.json`.
- **Pattern to follow:** `AnalysisSpec` in `market/analysis.py` (Pydantic model, validators, `extra="forbid"`), and how `cli.py` reads the analysis spec file.
- **Change:**

```python
TRACKERS_DIR_NAME = "trackers"  # inside the data folder

class KeepRule(BaseModel):
    field: str         # the name of an enum field in TrackerSpec.fields
    values: list[str]  # a listing is kept when its value for that field is one of these

class TrackerSpec(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,40}$")  # the file name and the URL part
    title: str = Field(min_length=1, max_length=60)  # shown as the page heading
    searches: list[SearchRequest] = Field(min_length=1, max_length=3)
    limits: HarvestLimits = Field(default_factory=HarvestLimits)
    fields: list[FieldSpec] = Field(min_length=1, max_length=8)
    keep: KeepRule | None = None
    group_by: list[str] = Field(min_length=1, max_length=2)  # field names; a date field groups by month
    max_new_details: int = Field(default=150, ge=1, le=300)  # listing pages fetched in one refresh at most
```

  Validators: field names are unique; every `group_by` name is a field; `keep.field` is a field of type `enum` and every `keep.values` entry is one of its `enum_values`; no search has a `page_cursor`.
  Functions: `load_tracker_spec(path: Path) -> TrackerSpec`; `list_tracker_specs(directory: Path) -> list[TrackerSpec]` (every `*.json` in the folder, sorted by `name`; a file that fails validation is skipped with a logged warning; a missing folder gives an empty list).
  Example spec: the content of section 6.
- **Done when:** `.venv/bin/pytest tests/test_tracker_spec.py -q` passes, with one test per validator, one that loads the example spec, and tests for the missing folder and the invalid file.

### Step 2. `listing_facts` table

- **Files:** `src/carousearch/storage.py`, new `tests/test_storage_listing_facts.py`.
- **Pattern to follow:** the `judgement_cache` table with `save_judgement` and `load_judgement`; `load_listing_rows` for chunked `IN` queries (`_QUERY_CHUNK_SIZE`); `to_text` and `from_text` for timestamps.
- **Change:** add to `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS listing_facts (
    listing_id   TEXT NOT NULL,
    fields_key   TEXT NOT NULL,   -- market.facts.fields_key: the field specs and the worker model that read them
    facts_json   TEXT NOT NULL,   -- {field name: value or null}
    extracted_at TEXT NOT NULL,
    PRIMARY KEY (listing_id, fields_key)
);
```

  Add `ListingFacts(listing_id: str, facts: dict[str, Any], extracted_at: datetime)`, `save_listing_facts(connection, fields_key, listing_id, facts, extracted_at)` (insert or replace) and `load_listing_facts(connection, fields_key, listing_ids) -> dict[str, ListingFacts]`.
  Also add `find_latest_finished_run(connection, request_hash) -> HarvestRun | None`: the newest run of that request whose stop reason is not `error`, whatever its age. If an existing function already does exactly this, use it and say so in the report.
- **Done when:** `.venv/bin/pytest tests/test_storage_listing_facts.py -q` passes: save then load, replace on a second save, a different `fields_key` is separate, more ids than one chunk, the latest finished run skips an `error` run.

### Step 3. Pure parts of fact reading

- **Files:** new `src/carousearch/market/facts.py`, new `tests/test_market_facts.py`.
- **Pattern to follow:** `agent/extraction.py` (`spec_cache_key`, `listing_text_block`, `coerce_value`).
- **Change:**
  - `fields_key(specs: Sequence[FieldSpec], model_name: str) -> str`: the first 16 hex characters of the SHA-256 of the canonical JSON of the specs plus the model name. Changing a field or the model gives a new key, so every listing is read again.
  - `listings_needing_facts(rows: Sequence[ListingRow], facts: Mapping[str, ListingFacts]) -> list[str]`: the ids with no facts, or whose facts are older than the row's `last_changed_at`. Row order is kept.
  - `tracked_listing_block(row: ListingRow, description: str | None) -> str`: `listing_text_block`'s shape with one extra line, `Listed price: <row.price_display>`, after the title. The model needs the listed price to tell a deposit from a full price.
  - `typed_facts(specs: Sequence[FieldSpec], answer_row: Mapping[str, Any]) -> dict[str, Any]`: every spec name mapped to `coerce_value(spec, answer_row.get(spec.name))`.
- **Done when:** `.venv/bin/pytest tests/test_market_facts.py -q` passes, covering each function, a changed listing being read again, and a test that the block holds nothing but the given listing's data and the three labels.
- **Flag:** this makes `market/` import from `agent/extraction.py`. That is intended. If the import pulls in Pydantic AI or the MCP SDK at module load, stop and report.

### Step 4. Refresh a tracker

- **Files:** new `src/carousearch/market/tracker.py`, new `tests/test_tracker.py`.
- **Pattern to follow:** `run_analyze_command` in `cli.py` for harvesting a spec's searches into one ordered set of listing ids; `RunTools.extract_with_model` in `agent/local_tools.py` for batching (`batched`, `LISTINGS_PER_MODEL_CALL`), matching answer rows to ids and surviving a failed batch; `tests/test_harvest.py` for the fixtures and `FakeCarousell`.
- **Change:**

```python
MAX_DETAIL_ERRORS = 3  # listing pages that fail in one refresh before the fetching stops

class FactExtractor(Protocol):  # agent.worker.WorkerJudge satisfies it
    model_name: str
    async def extract_fields(self, specs: Sequence[FieldSpec], listing_blocks: Sequence[str]) -> list[dict[str, Any]]: ...

@dataclass(frozen=True)
class TrackerRefresh:
    run_ids: list[int]
    listing_ids: list[str]            # the union of the runs, first occurrence first
    details_fetched: int
    facts_saved: int
    failed_listing_ids: list[str]     # page or model failed; read again on the next refresh
    waiting_listing_ids: list[str]    # beyond max_new_details; read on the next refresh

async def refresh_tracker(client, connection, spec, extractor, clock, reuse_within=DEFAULT_REUSE_WINDOW) -> TrackerRefresh
def load_tracked_listings(connection, spec, fields_key) -> list[TrackedListing]
```

  `refresh_tracker`, in order:
  1. `harvest` each search (as `run_analyze_command` does) and load the rows.
  2. `listings_needing_facts`; the first `spec.max_new_details` are read now, the rest are `waiting_listing_ids`.
  3. For each listing to read: a fresh cached detail (`storage.load_cached_listing_detail`, the 12-hour age `screening/store.py` uses) or `client.get_listing`, saved with `storage.cache_listing_detail`. A `CarousellBlockedError` propagates at once (hard constraint: stop when blocked). Any other `CarousellError` puts the listing in `failed_listing_ids`; after `MAX_DETAIL_ERRORS` of them the fetching stops and the listings not yet fetched join `waiting_listing_ids`.
  4. In batches of `LISTINGS_PER_MODEL_CALL`: `tracked_listing_block` per listing, `extractor.extract_fields(spec.fields, blocks)`, `typed_facts` per answer row, `storage.save_listing_facts` with `fields_key(spec.fields, extractor.model_name)`. A listing the model leaves out of its answer is not saved and goes to `failed_listing_ids`, so the next refresh reads it again (changed after the live run: `extract_with_model` gives such a listing all-null facts, which would exclude it for good); a listing the model answers with every field null is saved. A batch that raises Pydantic AI's `AgentRunError` goes to `failed_listing_ids` and the next batch still runs.
  `load_tracked_listings` (no Carousell, no model): for each search, `find_latest_finished_run` by `search_request_hash` of the request as `harvest` normalises it (no cursor, `limits.page_size`); the union of those runs' listing rows, each paired with its facts or `None`. `TrackedListing` is defined in step 5's module; create that module with only this dataclass now if needed so the commit compiles, and say so.
- **Tests (fake extractor: a small class with `model_name` and an async `extract_fields` that answers from a dict):** first refresh reads every listing; a second refresh reads nothing and makes no detail request; a listing whose price changed is read again; `max_new_details` leaves the rest waiting; a blocked detail request raises; three failed pages stop the fetching; a failed model batch does not lose the other batch; `load_tracked_listings` returns rows with and without facts.
- **Done when:** `.venv/bin/pytest tests/test_tracker.py -q` passes.

### Step 5. Price ranges

- **Files:** `src/carousearch/market/price_ranges.py`, new `tests/test_price_ranges.py`.
- **Pattern to follow:** `analyse`, `group_key` and `_group_results` in `market/analysis.py`. Use its `price_stats` and `UNKNOWN_KEY`.
- **Change:**

```python
@dataclass(frozen=True)
class TrackedListing:
    row: ListingRow
    facts: dict[str, Any] | None  # None: not read yet

@dataclass(frozen=True)
class PriceRange:  # one value of the second group_by field inside a section
    key: str
    stats: PriceStats
    listings: list[ListingRow]  # price ascending

@dataclass(frozen=True)
class PriceRangeSection:  # one value of the first group_by field
    key: str
    stats: PriceStats
    listings: list[ListingRow]  # price ascending
    ranges: list[PriceRange]    # empty when group_by has one field

@dataclass(frozen=True)
class PriceRangeReport:
    spec: TrackerSpec
    harvested_count: int
    kept_count: int
    excluded_count: int   # the keep rule did not match
    unread_count: int     # no facts yet
    unpriced_count: int   # kept, but no numeric price
    sections: list[PriceRangeSection]
    computed_at: datetime

def price_range_report(spec: TrackerSpec, tracked: Sequence[TrackedListing], now: datetime) -> PriceRangeReport
def group_value(field: FieldSpec, value: Any) -> str  # a date field: "YYYY-MM"; None: UNKNOWN_KEY; else str(value)
def months_until(month_key: str, now: datetime) -> int | None  # whole months from now's month (Singapore time) to "YYYY-MM"; None for other keys
```

  Order of operations: unique by listing id; set aside the unread; apply the keep rule (a null value does not match); set aside the unpriced; group. The counts add up: harvested = kept + excluded + unread + unpriced. Sections and ranges sort by key with `unknown` last. No outlier removal: the keep rule and the searches' `price_min` do that job, and every listing stays visible under its group.
- **Done when:** `.venv/bin/pytest tests/test_price_ranges.py -q` passes: the counts add up, one-field and two-field grouping, month keys from dates, `unknown` last, the keep rule with a null value, `months_until` across a year end and for a past month (negative).

### Step 6. Text and JSON output

- **Files:** new `src/carousearch/market/price_range_render.py`, new `tests/test_price_range_render.py`.
- **Pattern to follow:** `market/render.py` (`render_analysis_text`, `render_analysis_json`).
- **Change:** `render_price_ranges_text(report)`: a heading line, one counts line, then per section a line with its key, count, low, median and high, and under it one line per range (key, months from now for a month key, count, low, median, high). `render_price_ranges_json(report)`: the same data as JSON, with listing ids, titles, prices and URLs per range. `describe_tracker_refresh(refresh: TrackerRefresh) -> str`: one line (pages read, facts saved, failed, waiting).
- **Done when:** `.venv/bin/pytest tests/test_price_range_render.py -q` passes.

### Step 7. `carousearch track`

- **Files:** `src/carousearch/cli.py`, `tests/test_cli.py` (or a new `tests/test_cli_track.py` if `test_cli.py` splits by command already).
- **Pattern to follow:** `analyze` for the parser, the spec loading and the output; `run_ask_command` for the missing-key message, the late Pydantic AI imports and building the worker (`build_model(settings.worker_model, settings.keys)`, `WorkerJudge(model, settings.worker_model, UsageLedger())` as in `agent/run_prompt.py`); `outreach draft` for one `asyncio.run` around an async service call.
- **Change:** `carousearch track --spec <path or name> [--json] [--report-only]`. A bare name means `<data dir>/trackers/<name>.json`. Without `--report-only`: `refresh_tracker`, print `describe_tracker_refresh`, then the report and the worker's cost line (`format_cost_line`). With `--report-only`: no client, no model, no key needed; the report from `load_tracked_listings`. The command takes an optional `extractor` argument so tests pass the fake.
- **Done when:** the CLI tests pass: a refresh with the fake extractor prints the ranges, `--report-only` makes no request, `--json` parses, an unknown spec name and a missing key each give the usage error.

### Step 8. `/prices` pages

- **Files:** new `src/carousearch/web/price_routes.py`, new `src/carousearch/web/price_view_models.py`, new templates `prices.html` and `price_tracker.html`, `web/app.py` (include the router), `templates/base.html` or wherever the link to `/outreach` sits (add a "Prices" link next to it), `static/app.css`, new `tests/test_web_prices.py`.
- **Pattern to follow:** `web/outreach_routes.py`, `web/outreach_view_models.py` and `templates/outreach.html` for a page of its own; how those routes reach the database through `Services` (same lock and thread rules).
- **Change:** `GET /prices`: one row per spec in `<data dir>/trackers` (title, kept count, last updated). `GET /prices/{name}`: the report; 404 for an unknown name. Both read stored data only: no Carousell request, no model call, no button that starts one. They sit behind the existing password gate with no change to `access.py`. The `fields_key` uses the worker model name from the agent settings, the same as the CLI.
  Page content (the owner judges a screen by how much there is to read): heading = the spec's title; one line of counts ("114 listings · 16 excluded · updated 1 Dec 10:05"); per section a heading (the key, count, low to high) and a table with the columns **the second field's name**, **n**, **Low**, **Median**, **High**; a month key is shown as "Jan 2029" with the months from now beside it ("25 mo"). Each table row opens (`<details>`) to its listings: title as a link to Carousell, price. No explanatory sentences. Prices as whole dollars. On a phone (the stylesheet's 640px blocks) the table fits the width without sideways scrolling.
- **Done when:** `.venv/bin/pytest tests/test_web_prices.py -q` passes: the list page, a report page built from seeded rows and facts, an unknown name gives 404, an empty trackers folder gives an empty list page, and neither page makes a Carousell request (the fake client records none).

### Step 9. Docs

- **Files:** `README.md` (a "Price tracker" section: the spec file, `track`, the page, a note that a daily run is not scheduled yet), `CLAUDE.md` (module table rows, the command list and its count, the test count), `docs/ROADMAP.md` (a dated status paragraph), `docs/NEXT_STEPS.md` (current state; follow-ups: a daily schedule, price history over time, reading photos).
- **Done when:** every new command and module is named in the docs and the numbers match the code.

### Step 10. Whole-suite check (builder)

- `.venv/bin/pytest` passes with 1218 plus the new tests, 1 deselected. `.venv/bin/ruff check src tests` prints "All checks passed!". Report both outputs.

### Step 11. Live run (orchestrator only)

- Copy the example spec to `data/trackers/yamaha-r15.json`, run `carousearch track --spec yamaha-r15` once, compare the facts of the 20 listings sampled on 2026-12-01 against what their pages say, and open the page.

## 6. Example spec (`docs/examples/price_tracker.example.json`)

```json
{
  "name": "yamaha-r15",
  "title": "Yamaha R15",
  "searches": [
    {
      "query": "yamaha r15",
      "category": "7100",
      "price_min": 1000
    }
  ],
  "limits": {
    "max_pages": 10
  },
  "fields": [
    {
      "name": "listing_kind",
      "type": "enum",
      "enum_values": [
        "one_bike_full_price",
        "deposit_or_instalment_price",
        "several_bikes",
        "different_model",
        "not_a_bike_for_sale"
      ],
      "hint": "one_bike_full_price: one Yamaha R15 at its full price, even if instalments are also offered. deposit_or_instalment_price: the listed price itself is only a deposit or instalment. several_bikes: more than one motorcycle. different_model: not an R15. not_a_bike_for_sale: wanted, rental, parts, sold."
    },
    {
      "name": "variant",
      "type": "enum",
      "enum_values": [
        "V1",
        "V2",
        "V3",
        "V4",
        "M"
      ],
      "hint": "The Yamaha R15 version the seller states: V1, V2, V3, V4, or M for the R15M. Null when no version is stated or the bike is not an R15."
    },
    {
      "name": "coe_expiry",
      "type": "date",
      "hint": "The month and year the COE expires or is valid until, for the one bike offered, also when no day is given (COE till JAN 2030 is 2030-01-01). Null when only a year is stated or no COE date is stated. Never work it out from a registration date."
    }
  ],
  "keep": {
    "field": "listing_kind",
    "values": [
      "one_bike_full_price"
    ]
  },
  "group_by": [
    "variant",
    "coe_expiry"
  ]
}
```

## 7. Deviations to flag, not work around

- A reused function whose signature does not fit (say which, and what you would change).
- Anything that would need a Carousell request or a model call in a test.
- Any item word that seems needed in code.
- A web route that cannot read the database the way `/outreach` does.
- Any step whose "done when" cannot be met as written.
