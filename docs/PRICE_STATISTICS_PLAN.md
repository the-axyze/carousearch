# Price statistics plan

Written 2026-12-26 on `feature/price-statistics` (base `feature/listing-watch`, PR #10). The owner asked for "another
table with model and brand and a tracking of the current market average price with better statistics like median and
quartile pricing etc so we can use it as a gauge for pricing in terms of market".

Most of it exists. A price tracker (`carousearch track`, docs/PRICE_TRACKER_PLAN.md) already has a model read fields
such as the item's model from each listing, keeps only the comparable ones, groups them and computes count, minimum,
p25, median, p75, maximum and mean per group (`market.analysis.price_stats`). Three things are missing:

1. A tracker harvests its own searches and reads at most 300 listing pages per refresh. It should be able to take
   its listings from a **watched category** (`carousearch scrape`, docs/LISTING_WATCH_PLAN.md) instead: every open
   listing, pages already stored, no Carousell request.
2. The statistics are computed on the fly and never kept. They should be **stored on every refresh**, so the market
   can be followed over time.
3. There is no plain table of them. A **CSV** of the latest statistics should be written.

The brand is not code: it is one more field in the tracker's spec file, read by the tracker's model like the others.
No file in this plan except `docs/examples/market_statistics.example.json` (already written, untracked; commit it in
step 7, do not edit it) may name a kind of item, a brand or a domain term. Tests use the neutral fields of
`tests/test_price_ranges.py` (`kind`, `variant`, `expiry`, `item`).

## 1. How it is wired

```
cli.py  `track --spec <name>`  run_track_command
   │
market/tracker.py  refresh_tracker(spec)
   ├─ spec.watched_category is None ─> as today (harvest the spec's searches, fetch pages, read facts)
   └─ spec.watched_category set ────> refresh_watched_tracker
          storage.load_watched_listings ──> the open listings of the category
          storage.load_latest_version_times + market/facts.watched_listings_needing_facts (pure)
          storage.load_cached_listing_detail (any age) ──> the text to read; no Carousell request
          read_and_save_facts (unchanged) ──> listing_facts
   │
market/price_statistics.py (pure)  group_statistics(spec, tracked) ──> one entry per group, per level
storage.save_price_statistics ──> table price_statistics (one set of rows per refresh)
market/price_statistics.write_statistics_csv ──> <data dir>/statistics/<tracker name>.csv
```

## 2. Decisions (binding)

| Decision | Reason |
|---|---|
| `TrackerSpec.watched_category: str \| None`. A spec has either `searches` (one to three) or `watched_category`, never both, never neither | One spec format, two sources |
| A watched tracker's listings are the watched listings of that category with status `open` | Sold and reserved listings are not the current market |
| A watched tracker makes no Carousell request. It reads each listing's text from the detail cache at any age; a listing with no cached page is counted as failed | `scrape` keeps the pages current; two commands must not fetch the same pages |
| A watched listing needs reading when it has no facts, or its latest stored version is newer than its facts | A version is stored on every change of status, price or content |
| `max_new_details` does not apply to a watched tracker | It limits Carousell page fetches, and there are none |
| Statistics are computed for every prefix of `group_by`: with `["a", "b", "c"]`, per `a`, per `a + b`, and per `a + b + c` | One table answers "per brand", "per brand and model" and "per brand, model and year" |
| In statistics a date field groups by **year** (`"2031"`); the pages keep grouping it by month | A month holds too few listings for quartiles |
| Only kept listings with a price above 0 count, as in `price_range_report` | Same population as the pages |
| Statistics are stored and the CSV written by `carousearch track` after a refresh, not by `--report-only` and not by the web app's Refresh | One place writes history; the web page for it is not built |
| The table stores every group. The CSV leaves mean, p25, median and p75 empty for a group with fewer than `MIN_LISTINGS_FOR_QUARTILES` (5) listings | Quartiles of three listings mislead; the count, lowest and highest are still shown |
| A watched tracker cannot be the template of the web page's "Add" form (422, as an unknown template) | A new tracker made from a template copies its first search, and a watched one has none |

## 3. Steps

One commit per step, in order (the orchestrator commits). Run only the test files a step names; the whole suite once,
at step 8. Before each step, read the file named as its pattern.

### Step 1: a tracker spec can name a watched category (pure)

**`src/carousearch/market/tracker_spec.py`**:

```python
    searches: list[SearchRequest] = Field(default_factory=list, max_length=3)
    # A category `carousearch scrape` watches: the tracker reads that category's open listings instead of harvesting
    # searches of its own. A spec has searches or a watched category, not both.
    watched_category: str | None = Field(default=None, pattern=r"^\d+$")
```

In the existing `model_validator`: raise `ValueError("a tracker needs searches or a watched_category, not both")`
when both or neither are given. Update the module docstring.

**`tests/test_tracker_spec.py`** (pattern: its validation tests): a watched spec without searches validates; both
raises; neither raises; a non-numeric category raises; a spec with searches loads as before and its
`watched_category` is `None`; a watched spec round-trips through `save_tracker_spec` / `load_tracker_spec`.

Check: `.venv/bin/pytest tests/test_tracker_spec.py -q`.

### Step 2: storage for version times and statistics (SQLite I/O)

**`src/carousearch/storage.py`** (pattern: the category watch section).

```python
def load_latest_version_times(connection, listing_ids: Sequence[str]) -> dict[str, datetime]:
    """When each listing's latest stored version was captured, by listing id; listings with none are left out."""
```

Query in chunks of `_QUERY_CHUNK_SIZE`, as `load_listing_facts` does.

```sql
CREATE TABLE IF NOT EXISTS price_statistics (
    tracker_name  TEXT NOT NULL,
    computed_at   TEXT NOT NULL,     -- the same for every row of one refresh
    level         INTEGER NOT NULL,  -- how many group_by fields the group uses: 1, 2 or 3
    group_1       TEXT NOT NULL,     -- the group's value of the spec's first group_by field
    group_2       TEXT,              -- of the second; NULL at level 1
    group_3       TEXT,              -- of the third; NULL at levels 1 and 2
    listing_count INTEGER NOT NULL,
    mean          REAL NOT NULL,
    minimum       REAL NOT NULL,
    p25           REAL NOT NULL,
    median        REAL NOT NULL,
    p75           REAL NOT NULL,
    maximum       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS price_statistics_by_tracker ON price_statistics (tracker_name, computed_at);
```

```python
def save_price_statistics(connection, tracker_name: str, computed_at: datetime, statistics: Sequence[GroupStatistics]) -> None:
    """Append one refresh's statistics (one transaction)."""
def load_latest_price_statistics(connection, tracker_name: str) -> tuple[datetime, list[GroupStatistics]] | None:
    """The statistics of the tracker's most recent refresh that stored any, in the order saved; None when none."""
```

`GroupStatistics` is step 4's dataclass; to keep the steps in order, create
`src/carousearch/market/price_statistics.py` in this step with only its module docstring and the dataclass:

```python
@dataclass(frozen=True)
class GroupStatistics:
    group_values: tuple[str, ...]   # one value per group_by field used, in group_by order; its length is the level
    stats: PriceStats               # market.analysis.PriceStats
```

**New `tests/test_storage_statistics.py`** (pattern: `tests/test_storage_watch.py`): version times for listings
with one, several (the latest wins) and no version; statistics round-trip at levels 1, 2 and 3; two refreshes are
kept apart and the latest is loaded; another tracker's rows are not loaded; none gives `None`.

Check: `.venv/bin/pytest tests/test_storage_statistics.py tests/test_storage_watch.py -q`.

### Step 3: which watched listings need reading (pure)

**`src/carousearch/market/facts.py`**:

```python
def watched_listings_needing_facts(
    listing_ids: Sequence[str], facts: Mapping[str, ListingFacts], version_times: Mapping[str, datetime]
) -> list[str]:
    """The ids with no facts, or whose latest stored version is newer than their facts, in the order given."""
```

**`tests/test_market_facts.py`**: no facts; facts newer than the version (not needed); facts older (needed); no
version and facts present (not needed); order kept.

Check: `.venv/bin/pytest tests/test_market_facts.py -q`.

### Step 4: the tracker reads a watched category (SQLite and model I/O)

**`src/carousearch/market/tracker.py`**:

- `refresh_tracker` starts with `if spec.watched_category is not None: return await refresh_watched_tracker(...)`.
  Nothing else in it changes.
- New:

```python
async def refresh_watched_tracker(
    connection, spec: TrackerSpec, extractor: FactExtractor, clock, progress: ReadProgress | None = None
) -> TrackerRefresh:
    """Read the facts of the watched category's open listings that need it, from their stored pages. No Carousell
    request: `run_ids` is empty and `details_fetched` 0. A listing with no stored page is in `failed_listing_ids`."""

def watched_listing_ids(connection, category_id: str) -> list[str]:
    """The watched listings of the category whose status is open, sorted."""

def tracker_updated_at(connection, spec: TrackerSpec) -> datetime | None:
    """When the tracker's listings were last collected: the latest finish of its searches' harvests, or for a watched
    tracker the latest `last_checked_at` of its category's watched listings; None when there is neither."""
```

  `refresh_watched_tracker`: ids → `storage.load_listing_rows` → facts → version times →
  `watched_listings_needing_facts` → for each needed id, in order: `progress(index, total)` if given, then
  `storage.load_cached_listing_detail(connection, listing_id, clock(), timedelta.max)`; none → failed; else the
  block `tracked_listing_block(row, detail.description)` (a needed id with no row in `listings` is failed too) →
  `read_and_save_facts` (unchanged).
- `load_tracked_listings`: for a watched spec the ids are `watched_listing_ids(...)`; otherwise as today.
- **`src/carousearch/web/price_routes.py`**: `load_tracker` uses `tracker_updated_at(connection, spec)` in place of
  its `latest_tracker_runs` line. In the Add route, a template with a `watched_category` is answered like an unknown
  template (`UNKNOWN_TEMPLATE_MESSAGE`, 422).

**`tests/test_tracker.py`** (pattern: its refresh tests; set up the watch through `storage.save_watched_listing`,
`storage.add_listing_version`, `storage.cache_listing_detail` and `storage.upsert_listings`, not through a scrape):
a watched refresh reads every open listing and makes no Carousell request (`FakeCarousell.requests` empty); sold and
reserved listings are not read and not in `load_tracked_listings`; a second refresh reads nothing; a listing with a
newer version is read again; a listing with no cached page is in `failed_listing_ids`; `max_new_details` is
ignored; `progress` is called once per listing read; `tracker_updated_at` for both kinds and for neither.
**`tests/test_web_prices.py`** / **`tests/test_web_tracker_routes.py`**: a watched tracker's page shows its updated
time; Add with a watched template is 422 and starts no job.

Check: `.venv/bin/pytest tests/test_tracker.py tests/test_web_prices.py tests/test_web_tracker_routes.py -q`.

### Step 5: statistics per group, and their CSV (pure rows, one writer)

**`src/carousearch/market/price_statistics.py`** (pattern: `market/price_ranges.py` for the grouping,
`market/scrape_export.py` for the CSV). Module docstring: what it computes, "pure, except `write_statistics_csv`".

```python
MIN_LISTINGS_FOR_QUARTILES = 5
STATISTIC_COLUMNS = ("listing_count", "mean", "minimum", "p25", "median", "p75", "maximum")


def statistics_group_value(field: FieldSpec, value: Any) -> str:
    """`price_ranges.group_value`, except that a date field groups by year ("2031")."""


def group_statistics(spec: TrackerSpec, tracked: Sequence[TrackedListing]) -> list[GroupStatistics]:
    """For every prefix of `spec.group_by`, the price statistics of each group of kept listings with a price above 0.
    Ordered by level, then by count (largest first), then by the group values."""


def statistics_rows(spec: TrackerSpec, computed_at: datetime, statistics: Sequence[GroupStatistics]) -> list[dict[str, Any]]:
    """One CSV row per group: `computed_at`, one column per group_by field (empty beyond the group's level), then
    STATISTIC_COLUMNS. Mean, p25, median and p75 are empty below MIN_LISTINGS_FOR_QUARTILES listings; prices are
    rounded to whole dollars."""


def write_statistics_csv(path: Path, spec: TrackerSpec, computed_at: datetime, statistics: Sequence[GroupStatistics]) -> None:
    """The rows under a header; UTF-8 with a BOM; the parent folder is created."""
```

Reuse from `price_ranges.py` what it already has for "unique by id, read, kept, priced" and for a field by name
(`_unique_by_id`, `_is_kept`, `has_price`, `_field`, `group_value`): make the private ones public by dropping the
underscore (rename at their definitions and call sites) rather than copying them. Use `market.analysis.price_stats`.

**New `tests/test_price_statistics.py`** (pattern: `tests/test_price_ranges.py` and its helpers, which may move to
a shared `tests/price_examples.py` if both files need them): one, two and three group_by fields give one, two and
three levels; a date field groups by year here and still by month in `price_range_report`; a text field groups
without regard to case or spacing; unread, excluded and unpriced listings are left out; a null value is `unknown`;
the ordering; the statistics of a known set of prices (count, mean, quartiles); rows: columns in order, empty
cells beyond the level, the four cells emptied below five listings and filled at five, whole dollars; the file
reads back with `csv.DictReader` and starts with the BOM.

Check: `.venv/bin/pytest tests/test_price_statistics.py tests/test_price_ranges.py tests/test_web_prices.py -q`.

### Step 6: `track` stores and writes the statistics

**`src/carousearch/cli.py`**, `run_track_command` only (not `run_track_report_command`): after the refresh and
`load_tracked_listings`, still inside the open connection: `statistics = group_statistics(spec, tracked)`,
`storage.save_price_statistics(connection, spec.name, now, statistics)`; then
`write_statistics_csv(data_dir / STATISTICS_FOLDER_NAME / f"{spec.name}.csv", spec, now, statistics)` and, in text
mode only, a last line `Wrote <n> price statistics groups to <path>` after the cost line. Use one `now = _now()` for
the report, the table and the file. New in `config.py`: `STATISTICS_FOLDER_NAME = "statistics"`.

**`tests/test_cli_track.py`**: a refresh stores one set of rows and writes the file with the expected header;
`--json` prints no extra line but still stores and writes; `--report-only` stores nothing and writes no file; a
watched tracker end to end (seed the watch as in step 4) makes no Carousell request.

Check: `.venv/bin/pytest tests/test_cli_track.py tests/test_cli.py -q`.

### Step 7: docs

- `README.md`, in `## Price tracker`: a tracker over a watched category (the spec key, what it reads, no Carousell
  request, run `scrape` first); the statistics table and file (columns, the levels, the five-listing rule).
- `CLAUDE.md`: `market/` row (`price_statistics`; the tracker's watched source), `storage.py` row, the `track`
  command line comment, the test count.
- `docs/ROADMAP.md` status paragraph; `docs/NEXT_STEPS.md` 4.13 (built; not built: a page or chart of the history,
  statistics from the web Refresh, sold prices as a second gauge, a schedule).
- Commit `docs/examples/market_statistics.example.json` as it is.

### Step 8: gates

```bash
.venv/bin/pytest -q              # expect: 1580 + the new tests passed, 1 deselected
.venv/bin/ruff check src tests   # expect: All checks passed!
```

One run of each; never two test processes at once (WSL).

## 4. Not in this change

- No Carousell request and no model call by the builder. The orchestrating session runs the first real refresh.
- No web page for the statistics, no chart, no schedule, no change to `scrape`.
- No migration of the existing search-based trackers; they keep working as they are.
