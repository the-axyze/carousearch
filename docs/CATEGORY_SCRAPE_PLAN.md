# Category scrape plan

Written 2026-12-26 on `feature/category-scrape` (base `feature/price-tracker`). The owner asked for "a scraper just to
purely pull bike listings under the filter used motorcycles class 2B", with "all the information that is present in
the listing, such as description, pricing, number of likes, and how many people want this", and for proof that it is
"indeed pulling all the listings".

The result is one command, `carousearch scrape <category id>`, that:

1. collects the id of every listing in one category, in price bands small enough for Carousell to report an exact count;
2. fetches every listing's detail page data and stores it;
3. prints, per band, the count Carousell reported beside the count collected;
4. writes one CSV file with one row per listing.

No model is called. Nothing is filtered, ranked or judged. The code names no kind of item: the category is an argument.

## 1. Facts measured live on 2026-12-26 (do not re-measure; about 75 requests were spent, no block)

| Fact | Evidence |
|---|---|
| A category's count is exact only below 1,000 | collection 1595 with no price filter: `formattedTotal` `"1,000+"`, `total` 1000. With a price band: `"882"`, `"925"`, `"688"` |
| A capped count always ends in `+` | `"1,000+"` (1595), `"5,000+"` (7100) |
| The price filter takes cents and is inclusive | `price_max=4999.99` gave 882; `price_max=5000` gave 934; `price_min=price_max=5000` gave 52 (934 − 52 = 882) |
| Walking a band returns exactly its count | band `price_min=10000`: 15 pages, 688 distinct ids, reported 688 |
| The id set does not depend on the sort | same band, newest first and price high to low: the two sets of 688 ids are identical |
| The condition filter changes nothing in this category | same band with the four used conditions: 688 |
| A count request can use `page_size=1` | same totals as with 48 |
| The detail response carries display fields that the listing object lacks | `data.screens[0].groups[].fields[]`, each with `meta.field_name` and `meta.default_value`. Seen: `make` (`"Yamaha"`), `vehicle_motorbike_type` (`"Scooter"`), `popular_listing_nudge` (`"13 people also want this!"`), `likes_count` (`"37 Likes"`), `meetup_description`, and copies of title, price, description, collection, time_created |
| `popular_listing_nudge` is the "people want this" number | on 3 of 4 sampled listings (`"2 people also want this!"`, `"9 …"`, `"13 …"`); absent on the fourth |
| Likes are the same on the card and the detail | 362 / 362, 342 / 342, 228 / 228 |
| `offer_count` and `comments_count` carry nothing | 0 on listings with 228 to 362 likes; `offer_count` is only in the HTML page |

Sorting by price is used for the walk because a bump moves a listing to the front under "recent", which can make a
listing on a later page slip past a walk in progress; a price order does not move when a listing is bumped.

## 2. How it is wired

```
cli.py  `scrape <category id>`  ──>  run_scrape_command
                                        │
          market/category_scrape.py  scrape_category(client, connection, category_id, detail_max_age, clock, progress)
                │                                   │
   collect_listing_ids                        fetch_details
     per price band:                            per listing id:
       client.search (page_size=1) ─ count        storage.load_cached_listing_detail  (fresh? skip)
       capped?  market/price_bands.split_price_band   client.get_listing ─> storage.cache_listing_detail
       exact?   market/harvest.harvest ─ ids
                                        │
          market/scrape_report.render_scrape_report(scrape)  ──> stdout
          market/scrape_export.write_listings_csv(path, details) ──> data/scrapes/category-<id>.csv
```

Reused as they are: `CarousellClient` (the only network path, with its rate limiter), `market.harvest.harvest` (walks a
search's pages, stores the cards in `listings`, records the run), `storage.cache_listing_detail` and
`storage.load_cached_listing_detail` (the `listing_detail_cache` table). No new table.

## 3. Decisions (binding)

| Decision | Reason |
|---|---|
| A band is whole dollars, half-open: `low <= price < upper`. Sent as `price_min=low` (omitted when `low` is 0) and `price_max=upper − 0.01` (omitted when `upper` is `None`) | Bands neither overlap nor leave a gap, so the band counts add up to the category's count |
| Start from one band, `PriceBand(0, None)`. A band whose count ends in `+` is split in two and each half is counted again | No band list to maintain when the market grows |
| Split rule: an open band `(low, None)` splits at `max(low * 2, 1000)`; a closed band splits at `(low + upper) // 2`; a closed band one dollar wide cannot be split and raises `ValueError` | The smallest rule that always ends |
| The walk sorts price low to high and never reuses an earlier harvest run (`reuse_within=None`) | Section 1; a completeness check must compare counts taken minutes apart, not hours |
| The detail's display fields are stored on `ListingDetail.display_fields` (`dict[str, str]`), filled by the parser | The "people want this" number and the seller-entered fields live only there; every other caller of `get_listing` gets them too |
| `ListingDetail.attributes` is not changed | Out of scope; it is shown to models elsewhere |
| A listing whose cached detail is younger than `--detail-max-age-hours` (default 24) is not fetched again | A run that stops can be run again and picks up where it stopped |
| A detail that fails with `CarousellHTTPError` or `CarousellSchemaError` is counted as failed and the run goes on; 5 failures in a row re-raise the last one; `CarousellBlockedError` is never caught | A listing deleted mid-run must not stop the run; a block or an outage must (CLAUDE.md, Hard constraints) |
| A band is `complete` when collected equals reported. The report says so per band and overall; the exit code is 0 either way | The owner reads the report; a listing added or removed during a run is not a failure of the command |
| The CSV is always written, to `<data dir>/scrapes/category-<category id>.csv`, overwriting the last one | One file to open; `data/` is gitignored |

## 4. Steps

One commit per step, in order. While building, run only the test files a step names. Run the whole suite once, at step 8.
Before each step, read the file named as its pattern.

### Step 1: display fields on the listing detail (pure)

**`src/carousearch/filters/schema.py`**, in `ListingDetail`, after `attributes`:

```python
    # What the listing page shows per Carousell field name, as text, e.g. {"<field_name>": "<text shown>"}: the
    # seller-entered category fields and Carousell's own lines (such as how many people want the listing). Empty in
    # details cached before 2026-12-26.
    display_fields: dict[str, str] = Field(default_factory=dict)
```

**`src/carousearch/carousell/parse.py`**:

```python
def listing_display_fields(screen: Mapping[str, Any]) -> dict[str, str]:
    """The text fields a listing-detail screen shows, by Carousell field name: every `groups[].fields[]` entry whose
    `meta.default_value` is a non-blank string, stripped. Fields holding lists or objects (photos, meet-ups, the
    seller panel) are left out; the listing object already carries them."""
```

- `parse_listing_detail_response` passes `listing_display_fields(screen)` of the screen that holds the listing.
- `parse_listing_detail(listing_json: dict, display_fields: dict[str, str] | None = None)` sets
  `display_fields=display_fields or {}`.
- A screen without `groups`, a group without `fields`, a field without `meta` or `field_name`: skipped, no error
  (pattern: `listing_attributes` just below, which tolerates any shape).

**`tests/test_parse.py`** (pattern: its existing listing-detail tests). The fixture `listing_detail.json` has
`"groups": []`; build the groups in the test on a deep copy of the fixture, as `tests/test_harvest.py::search_page`
rewrites the search fixture. Use neutral names (`"field_a"`, `"Value A"`). Cover: string fields are read and stripped;
a list value, a dict value, `None`, a blank string, a field with no `field_name` are left out; no `groups` key gives
`{}`; `parse_listing_detail_response` returns them on `display_fields`; a detail saved without the key still loads
(`ListingDetail.model_validate` of a dump with `display_fields` removed).

Check: `.venv/bin/pytest tests/test_parse.py tests/test_schema.py tests/test_storage.py -q` passes.

### Step 2: price bands (pure)

**New `src/carousearch/market/price_bands.py`** (pattern: `market/limits.py` for size, `market/harvest.py::decide_stop`
for a documented pure rule). Module docstring: what a band is, why bands exist (section 1, first row), "Pure, no I/O".

```python
FIRST_SPLIT_PRICE = 1000
SMALLEST_PRICE_STEP = 0.01  # Carousell's price filter takes cents and includes both ends


@dataclass(frozen=True)
class PriceBand:
    """Whole-dollar prices `low <= price < upper`; `upper` None means no upper end."""

    low: int
    upper: int | None


WHOLE_PRICE_RANGE = PriceBand(0, None)


def is_exact_total(total_display: str | None) -> bool:
    """Whether Carousell's shown count is the real count: "882" is, "1,000+" and a missing count are not."""


def split_price_band(band: PriceBand) -> tuple[PriceBand, PriceBand]:
    """The two halves of a band (section 3's split rule). Raises ValueError for a closed band one dollar wide."""


def band_search_request(category_id: str, band: PriceBand, page_size: int) -> SearchRequest:
    """The search for one band of a category: price low to high, `price_min` left out when the band starts at 0,
    `price_max` one cent under `upper` or left out when the band has no upper end."""


def band_label(band: PriceBand) -> str:
    """"S$0 to S$999", "S$16,000 and up"."""
```

**New `tests/test_price_bands.py`** (pattern: `tests/test_hashing.py`, plain pure tests). Cover: `is_exact_total` for
`"882"`, `"0"`, `"1,000+"`, `"5,000+"`, `None`; the split of `(0, None)` → `(0, 1000)`, `(1000, None)`; of
`(1000, None)` → `(1000, 2000)`, `(2000, None)`; of `(4000, 8000)` → `(4000, 6000)`, `(6000, 8000)`; of `(5, 8)` →
`(5, 6)`, `(6, 8)`; of `(5, 6)` raises; the halves always share the boundary and keep the outer ends; the request of
`(0, 1000)` has no `price_min` and `price_max == 999.99`; of `(1000, None)` has `price_min == 1000` and no
`price_max`; category, sort and page size are set; both labels.

Check: `.venv/bin/pytest tests/test_price_bands.py -q` passes.

### Step 3: the scrape (Carousell and SQLite I/O)

**New `src/carousearch/market/category_scrape.py`** (pattern: `market/harvest.py`: module docstring naming the I/O,
frozen dataclasses for results, injected client, connection and clock, a `logger`, an optional progress callback).

```python
MAX_BAND_PAGES = 50  # HarvestLimits' ceiling; an exact band has under 1,000 listings, at most 21 pages of 48
MAX_CONSECUTIVE_DETAIL_FAILURES = 5

DetailProgress = Callable[[int, int], None]  # (details handled so far, details in all)


@dataclass(frozen=True)
class BandResult:
    band: PriceBand
    reported_total: int      # what Carousell said the band holds, asked just before the walk
    listing_ids: list[str]   # what the walk returned


@dataclass(frozen=True)
class DetailCounts:
    fetched: int             # asked of Carousell in this run
    already_fresh: int       # stored within the allowed age, not asked again
    failed_ids: list[str]    # Carousell answered with an error (usually a listing removed mid-run)


@dataclass(frozen=True)
class CategoryScrape:
    category_id: str
    bands: list[BandResult]  # ordered by price
    listing_ids: list[str]   # every band's ids, in band order, each id once
    details: DetailCounts


def scrape_category(client, connection, category_id, detail_max_age, clock, progress=None) -> CategoryScrape:
    """Collect every listing id of the category, then fetch and store every listing's detail."""


def collect_listing_ids(client, connection, category_id, clock) -> list[BandResult]:
    """Count, split and walk price bands until every band's count is exact (section 3)."""


def fetch_details(client, connection, listing_ids, detail_max_age, clock, progress=None) -> DetailCounts:
    """Fetch and store the detail of each listing that has no fresh stored one."""
```

`collect_listing_ids`, flat:

```python
pending = [WHOLE_PRICE_RANGE]
results = []
while pending:
    band = pending.pop()
    count = client.search(band_search_request(category_id, band, page_size=1))
    if not is_exact_total(count.total_display):
        pending.extend(split_price_band(band))
        continue
    listing_ids = []
    if count.total:
        outcome = harvest(client, connection, band_search_request(category_id, band, MAX_PAGE_SIZE),
                          HarvestLimits(max_pages=MAX_BAND_PAGES), clock, reuse_within=None)
        listing_ids = outcome.listing_ids
    results.append(BandResult(band, count.total or 0, listing_ids))
return sorted(results, key=lambda result: result.band.low)
```

`harvest` overrides the request's page size with the limits' own, which defaults to `MAX_PAGE_SIZE`; that is fine.

`fetch_details`: for each id in order: `storage.load_cached_listing_detail(connection, listing_id, clock(),
detail_max_age)` not `None` → `already_fresh`. Otherwise `client.get_listing(listing_id)` then
`storage.cache_listing_detail(connection, detail, clock())` → `fetched`, and the failure streak resets. On
`CarousellHTTPError` or `CarousellSchemaError`: log a warning with the id, add to `failed_ids`, and when the streak
reaches `MAX_CONSECUTIVE_DETAIL_FAILURES` re-raise. Call `progress` after each id.

`scrape_category` de-duplicates ids across bands keeping first position (bands do not overlap; this guards a listing
whose price changed mid-run).

**New `tests/test_category_scrape.py`** (pattern: `tests/test_harvest.py`: `FakeCarousell`, a temporary database, a
fixed clock; copy its `search_page` helper's approach). Helpers the tests need:

- a count response: the search fixture with `data.formattedTotal` and `data.total` rewritten
  (`{"value": {"low": n, "high": 0, "unsigned": false}}`; for zero, `"total": {}`, `"formattedTotal": "0"` and no
  `results` / `hasMore`, as `tests/fixtures/search_no_results.json` shows);
- a detail response: `listing_detail.json` with `data.screens[0].meta.default_value.id` rewritten to the asked id
  (the fixture alone would store every listing under one id).

`FakeCarousell(api_responses=[...])` serves the responses in order; the request order is fixed by the code above
(`pending.pop()` takes the last band first), so write the queue in that order and assert on
`carousell.api_requests` (bodies via `json.loads(request.content)`).

Cover: a category whose first count is exact (one count, one walk, ids returned, `reported_total` set, no price
filter sent); a capped first count splits into `(0, 1000)` and `(1000, None)` and both are walked, results ordered by
price; a zero band makes no walk request; the walk request sorts price low to high and carries the band's price
filter; `fetch_details` fetches and stores each id (`storage.load_cached_listing_detail` then finds it); a fresh
stored detail is not fetched again (no request made) and an old one is; an HTTP 404 on one detail lands in
`failed_ids` and the next id is still fetched; five failures in a row raise `CarousellHTTPError`; a Cloudflare
challenge (`tests/fixtures/cloudflare_challenge.json`, see how `tests/test_harvest.py` builds a blocked response)
raises `CarousellBlockedError` at once; `progress` is called once per id; `scrape_category` joins both halves and
lists a repeated id once.

Check: `.venv/bin/pytest tests/test_category_scrape.py tests/test_harvest.py -q` passes.

### Step 4: the completeness report (pure)

**New `src/carousearch/market/scrape_report.py`** (pattern: `market/price_range_render.py`: pure, a result in, a
string out).

```python
def is_band_complete(result: BandResult) -> bool:
    """Collected as many listings as Carousell reported."""


def render_scrape_report(scrape: CategoryScrape) -> str:
```

Output, exactly this shape (thousands separators; columns aligned with `str.ljust` / `str.rjust`):

```
Category 1595
Price band            Reported  Collected
S$0 to S$999               212        212
S$1,000 to S$1,999         341        340  differs
S$16,000 and up            120        120
Total                      673        672
Listings: 672 collected of 673 reported, 1 band differs
Details: 660 fetched, 10 already stored, 2 failed (1234567890, 1234567891)
```

The `Listings:` line reads `complete, every band matches` in place of `N band(s) differ` when every band is complete.
`Total` collected is `len(scrape.listing_ids)`. The failed ids are listed in full only up to 20, then `and N more`.

**New `tests/test_scrape_report.py`**: every band complete; one band short; one band over; no failed details (no
brackets); more than 20 failed ids; an empty category (one band, 0 and 0).

Check: `.venv/bin/pytest tests/test_scrape_report.py -q` passes.

### Step 5: the CSV export (pure rows, one writer)

**New `src/carousearch/market/scrape_export.py`**. Module docstring: rows are pure; `write_listings_csv` writes a file.

```python
# Display fields whose content the fixed columns already carry.
DISPLAY_FIELDS_IN_FIXED_COLUMNS = frozenset({"title", "price", "description", "collection", "time_created", "likes_count"})
PEOPLE_WANT_THIS_FIELD = "popular_listing_nudge"   # shown as e.g. "13 people also want this!"
LIST_SEPARATOR = " | "


def leading_integer(text: str | None) -> int | None:
    """The whole number a text starts with ("13 people also want this!" -> 13); None when it starts with none."""


def export_row(detail: ListingDetail) -> dict[str, Any]:
    """One listing's fixed columns."""


def display_columns(details: Sequence[ListingDetail]) -> list[str]:
    """The display field names found on any listing, sorted, without DISPLAY_FIELDS_IN_FIXED_COLUMNS."""


def write_listings_csv(path: Path, details: Sequence[ListingDetail]) -> None:
    """The fixed columns, then one column per display field; UTF-8 with a BOM so a spreadsheet reads it."""
```

Fixed columns, in this order, and where each comes from (`raw` is `detail.raw`, read with `.get`; a missing value is
an empty cell):

| Column | Source |
|---|---|
| `listing_id`, `listing_url`, `title` | the model |
| `price`, `currency`, `price_display` | the model |
| `original_price` | `raw["original_price_formatted"]` |
| `like_count` | the model |
| `people_want_this` | `leading_integer(detail.display_fields.get(PEOPLE_WANT_THIS_FIELD))` |
| `status` | `raw["status"]` |
| `condition` | `detail.condition_label` |
| `category_id`, `category_name` | the model |
| `description` | the model |
| `created_at`, `last_modified_at` | the model, ISO 8601 |
| `expires_at` | `raw["expiry_date"]` |
| `photo_count`, `photo_urls` | `len(detail.image_urls)`, the URLs joined with `LIST_SEPARATOR` |
| `meetup_available`, `mailing_available` | the model |
| `meetup_locations` | each location's `name`, joined with `LIST_SEPARATOR` |
| `seller_username`, `seller_id` | the model |
| `seller_type` | `raw["flags"]["seller_type"]` |
| `seller_joined_at`, `seller_rating`, `seller_review_count`, `seller_response_rate` | the model |
| `seller_positive_reviews`, `seller_neutral_reviews`, `seller_negative_reviews`, `seller_followers` | `raw["seller"]`: `positive_reviews_count`, `neutral_reviews_count`, `negative_reviews_count`, `followers_count` |
| `seller_mobile_verified`, `seller_id_verified` | `detail.seller_verification` |

Then the display columns, each cell `detail.display_fields.get(name, "")`. Use `csv.DictWriter`; create the parent
folder.

**New `tests/test_scrape_export.py`** (build details by parsing the fixture, then `model_copy(update=...)`).
Cover: `leading_integer` (`"13 people also want this!"` → 13, `"2 …"` → 2, `"people"` → None, `None` → None, `""` →
None); a row's fixed values, including each `raw` source and a detail whose `raw` lacks them (empty cells, no
error); joined photo URLs and meet-up names; `display_columns` is the sorted union minus the fixed-column fields;
the written file's header order, one row per detail, a description with newlines and commas reads back intact with
`csv.DictReader`, and the file starts with the BOM.

Check: `.venv/bin/pytest tests/test_scrape_export.py -q` passes.

### Step 6: the `scrape` command

**`src/carousearch/cli.py`** (pattern: the `harvest` command end to end: its parser block, its branch in `main`,
`run_harvest_command`).

- Parser: `scrape = commands.add_parser("scrape", help="pull every listing of one category, with its details, into the database and a CSV file")`,
  positional `category` (`help="Carousell collection id, e.g. 5707"`), `--detail-max-age-hours` (float, default 24,
  `help="do not fetch a listing again when its stored detail is younger than this (default %(default)s)"`),
  `--output` (`Path`, `help="CSV file to write (default <data dir>/scrapes/category-<id>.csv)"`).
- `main`: validate the category by building `SearchRequest(category=arguments.category)` (its validator's
  `ValueError` is already turned into a usage error), then open the client and call `run_scrape_command`.
- New in `config.py`, beside `DATABASE_FILE_NAME`: `SCRAPES_FOLDER_NAME = "scrapes"`.

```python
def run_scrape_command(
    client: CarousellClient, category_id: str, detail_max_age: timedelta, output_path: Path, data_dir: Path,
    output: TextIO, errors: TextIO,
) -> int:
    """Scrape the category, print the completeness report and write the CSV. Progress goes to `errors`: one line
    when the ids are in, then one per 100 details."""
```

After `scrape_category`, load each id's stored detail for the CSV with
`storage.load_cached_listing_detail(connection, listing_id, _now(), timedelta.max)`; skip an id with none (a failed
detail never stored). Print the report, then `Wrote <n> listings to <path>`.

The module docstring's command list gains `scrape`.

**New `tests/test_cli_scrape.py`** (pattern: `tests/test_cli.py`'s harvest tests and its `run_cli` helper; reuse the
response helpers of step 3 by importing them from `tests/test_category_scrape.py`, or move them to a new
`tests/scrape_examples.py` if both files need them, as `tests/tracker_examples.py` does). Cover: a small category end
to end (exit 0, report on stdout, CSV exists with one row per listing and the header of step 5); `--output` is
honoured; a non-numeric category is a usage error with no request made; a second run within the age makes no detail
request; a Cloudflare challenge exits with `EXIT_FAILURE` and the error line.

Check: `.venv/bin/pytest tests/test_cli_scrape.py tests/test_cli.py -q` passes.

### Step 7: docs

- `README.md`: a `### scrape` section after `### harvest` (what it does, the command, a sample report, the CSV
  columns in one table, the cost: about 10 count requests, one request per 48 listings, one per listing, so a category
  of 2,500 takes 45 to 60 minutes; rerun to resume).
- `CLAUDE.md`: the `scrape` line in Commands; `cli.py (16 commands)` in the diagram; the `market/` row gains
  `price_bands` (pure), `category_scrape` (I/O), `scrape_report` and `scrape_export` (pure, one CSV writer); the
  `filters/schema.py` row mentions `display_fields`; the test count after step 8.
- `docs/CAROUSELL_ACCESS_NOTES.md`: a section `## 11. Category scrape probe (2026-12-26)` holding section 1's table
  as it stands, plus: "about 75 requests from the home machine at 1.0 s ± 0.3 s, no block".
- `docs/ROADMAP.md`: `## Category scrape status (2026-12-26)`, one paragraph.
- `docs/NEXT_STEPS.md`: `### 4.11 Category scrape (built 2026-12-26, branch feature/category-scrape)`: what is
  built, and not built: likes and want counts over time (needs a snapshot per run), sold detection, a schedule.

### Step 8: gates

```bash
.venv/bin/pytest -q              # expect: 1425 + the new tests passed, 1 deselected
.venv/bin/ruff check src tests   # expect: All checks passed!
```

One run of each. The owner's machine is WSL: never run two test processes at once.

## 5. Not in this change

- No live Carousell request by the builder: tests are offline. The orchestrating session runs the first real scrape.
- No snapshot history, no schedule, no web page, no change to the price tracker or to `ListingDetail.attributes`.
- No new table, no new dependency.
