# Listing watch plan

Written 2026-12-26 on `feature/listing-watch` (base `feature/category-scrape`, PR #9). The owner asked to "store this
in a db and monitor changes to it, whether sold or reserved or still open etc and price and use a hash to track if the
listing changes", and to "collate all those that changed so that we can proceed with the next step for those
listings".

After this change, every `carousearch scrape <category id>` run also:

1. keeps one row per listing of the category with its status, price and a hash of its page content;
2. checks the listings that dropped out of the search to learn whether they are reserved, sold, inactive or deleted;
3. stores a full copy of a listing's page every time its status, price or content changes;
4. logs what changed, prints the counts and writes this run's changes to a second CSV file.

No model is called. The code names no kind of item.

## 1. Facts measured live on 2026-12-26 (do not re-measure)

| Fact | Evidence |
|---|---|
| Only open listings are in search results | all 2,495 listings scraped today have status `L` except one `I` |
| A listing that left the search still answers the detail request | 15 of the 710 listings gone since 2026-12-01 were fetched: 6 `D`, 4 `S`, 3 `I`, 2 `R` |
| Status codes | `L` open, `R` reserved, `S` sold, `I` inactive, `D` deleted, `H` hidden (seen once on 2026-12-01) |
| `R`, `S` and `I` keep the whole listing | title, price, description, photos, seller; `status_updated` is when the status changed (a sold listing: `2026-12-03T07:46:44Z`) |
| `D` is emptied | the listing object holds only `collection` and `status`; `id` is 0, there is no `seller`. `parse_listing_detail_response` raises `CarousellSchemaError` on it |
| The search card carries what the existing card hash covers | title, price, condition (`market.hashing.listing_content_hash`); 289 such changes were logged today against 2026-12-01 |
| A description-only edit does not show on this category's cards | the card's text lines are the title, the price and the make |
| Churn | between 2026-12-01 and 2026-12-26: 710 listings gone, 630 new, 1,865 in both |

## 2. How it is wired

```
cli.py  run_scrape_command
   │
market/category_scrape.py  scrape_category
   ├─ collect_listing_ids ───────────────> ids in search + ids whose card changed (from harvest's UpsertSummary)
   ├─ storage.load_watched_listings ─────> what the last run knew
   ├─ fetch_details(ids in search + ids that left it, always_fetch=...)
   │      client.get_listing_raw ─> parse.listing_status_code ─ "D"? ─> deleted_ids (nothing stored)
   │                              └> parse.parse_listing_detail_response ─> storage.cache_listing_detail
   └─ record_listing_changes
          market/listing_watch.observe_listing     (pure: status, price, content hash of one page)
          market/listing_watch.classify_changes    (pure: previous row + observation -> events)
          storage.save_watched_listing / add_listing_version / add_listing_events
   │
market/scrape_report.py   + "Changes since the last run"
market/scrape_export.py   category-<id>.csv (every watched listing, with status)
                          category-<id>-changes.csv (this run's events, one row each)
```

## 3. Decisions (binding)

| Decision | Reason |
|---|---|
| Three things are tracked per listing, independently: **status**, **price**, **content hash** | Each gives its own kind of change, so "price dropped" is never mixed up with "description edited" |
| The content hash (`market.hashing.listing_page_hash`) covers title, description, condition label, photo URLs, meet-up and mailing flags, meet-up location names, and the display fields except `price`, `likes_count`, `popular_listing_nudge` and `time_created` | Likes, the want count and "3 hours ago" change without the seller touching the listing; price has its own column |
| Status is Carousell's code mapped to a word (`ListingStatus`); a code never seen is `unknown` | One place knows the codes |
| A listing that is out of the search and whose own category is no longer the watched one is `moved`; a listing found in the search is never `moved` | Otherwise it would be re-checked on every run for ever; the second half keeps a parent category working (review correction) |
| Change kinds: `new`, `status_changed`, `price_changed`, `edited`. One listing can get several in one run | |
| A deleted listing keeps its last price and hash; only its status changes | Carousell returns nothing else for it |
| Every run always fetches: listings whose card changed, listings whose card price differs from the price the watch stored (review correction: catches a change whose fetch never happened because a run stopped), listings in the search whose stored status is not `open`, and watched listings with status `open` or `reserved` that are not in the search. Everything else is fetched only when its stored detail is older than `--detail-max-age-hours` | Changes are caught on the run they happen; description-only edits are caught by the periodic refresh |
| `--detail-max-age-hours` default goes from 24 to 168 | A daily run costs a few hundred requests, and every listing is still re-read weekly |
| A full copy of the page (`listing_versions`) is stored whenever a listing gets any event and a page exists | "re-store the information" when it changes; the detail cache is overwritten by later fetches, versions are not |
| All events of one run share one `detected_at` | "This run's changes" is "the events with the latest `detected_at`" |
| The first run of a category logs every listing as `new` | That is what it is to the watch |
| The main CSV lists every watched listing, whatever its status, from its page as last fetched (the detail cache; review correction, so likes and want counts stay current) | Sold and reserved listings stay visible with their last asking price |
| Names: `WatchedListing`, `ListingEvent`, tables `watched_listings`, `listing_versions`, `listing_events` | `TrackedListing` (price tracker) and `ListingChange` (`listing_changes`, the card log) are taken |

## 4. Steps

One commit per step, in order (the orchestrator commits). Run only the test files a step names; the whole suite once,
at step 10. Before each step, read the file named as its pattern.

### Step 1: read a listing's status code from the raw detail (pure)

**`src/carousearch/carousell/parse.py`**, next to `parse_listing_detail_response`:

```python
def listing_status_code(response_json: Any) -> str | None:
    """Carousell's status code of the listing in a listing-detail response ("L", "R", "S", "I", "D", ...), or None
    when the response holds no listing object. Works on a deleted listing, which `parse_listing_detail_response`
    cannot parse (its object holds only the status and the category)."""
```

It reads `data.screens[].meta.default_value.status` of the first screen whose `default_value` is a dict (do not
require `"id"`: a deleted listing's id is 0 but present; require only a dict with a `"status"` string).

**`tests/test_parse.py`**: the fixture's code (`"L"`); a deleted listing built on a deep copy of the fixture
(`default_value = {"collection": {...}, "status": "D", "id": 0}`) gives `"D"` while `parse_listing_detail_response`
raises `CarousellSchemaError` on it; no screens, a screen with `default_value: null`, a non-string status give `None`.

Check: `.venv/bin/pytest tests/test_parse.py -q`.

### Step 2: the page content hash (pure)

**`src/carousearch/market/hashing.py`** (pattern: `listing_content_hash` in the same file; reuse `_short_sha256`):

```python
# Display fields that change without the seller editing the listing, and the price, which is tracked on its own.
DISPLAY_FIELDS_OUTSIDE_PAGE_HASH = frozenset({"price", "likes_count", "popular_listing_nudge", "time_created"})


def listing_page_hash(detail: ListingDetail) -> str:
    """Hash of what the seller wrote on a listing's page, hex, first 16 characters: title, description, condition
    label, photo URLs, the meet-up and mailing flags, the meet-up location names and the display fields outside
    DISPLAY_FIELDS_OUTSIDE_PAGE_HASH (sorted by name). Price, status, likes and every timestamp are left out."""
```

Update the module docstring (three hashes now).

**`tests/test_hashing.py`**: equal details hash equal; each covered part changes the hash (one test, parametrised:
title, description, condition_label, image_urls, meetup_available, mailing_available, a meet-up location name, an
added display field, a changed display field value); price, like_count, `raw`, `created_at`, `last_modified_at`,
the seller fields and each of the four excluded display fields do not; display field order does not; 16 hex chars.
Build details by parsing `tests/fixtures/listing_detail.json` and `model_copy(update=...)`.

Check: `.venv/bin/pytest tests/test_hashing.py -q`.

### Step 3: statuses, observations and change classification (pure)

**New `src/carousearch/market/listing_watch.py`** (pattern: `market/price_bands.py`: docstring, frozen dataclasses,
small documented pure functions; `StrEnum` with semantic values as in `filters/schema.py`). "Pure, no I/O."

```python
class ListingStatus(StrEnum):
    OPEN = "open"
    RESERVED = "reserved"
    SOLD = "sold"
    INACTIVE = "inactive"
    DELETED = "deleted"
    HIDDEN = "hidden"
    MOVED = "moved"        # still listed, but no longer in the watched category
    UNKNOWN = "unknown"    # a Carousell code not seen before


STATUS_BY_CODE = {"L": OPEN, "R": RESERVED, "S": SOLD, "I": INACTIVE, "D": DELETED, "H": HIDDEN}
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
    category_id: str
    listing_id: str
    detected_at: datetime
    kind: ChangeKind
    old_value: str | None   # the status word, or the price as text; None for new and edited
    new_value: str | None


def status_from_code(code: str | None) -> ListingStatus: ...

def observe_listing(category_id: str, detail: ListingDetail, in_search: bool) -> ListingObservation:
    """Status (MOVED when not in the search and `detail.category_id` is set and differs from `category_id`, else from
    `detail.raw["status"]`), price and `listing_page_hash`."""

def deleted_observation(listing_id: str) -> ListingObservation: ...

def classify_changes(
    category_id: str, previous: WatchedListing | None, observation: ListingObservation, detected_at: datetime
) -> list[ListingEvent]:
    """No previous row: one NEW event (new_value the status). Otherwise, in this order: STATUS_CHANGED when the
    status differs; PRICE_CHANGED when the observation has a page and its price differs; EDITED when it has a page
    and its hash differs. Empty when nothing differs."""

def next_watched_listing(
    category_id: str, previous: WatchedListing | None, observation: ListingObservation, checked_at: datetime
) -> WatchedListing:
    """The row to store after a check: the observation's status; its price and hash, or the previous ones when it
    has no page; `first_seen_at` kept from the previous row, else `checked_at`."""

def ids_to_recheck(watched: Mapping[str, WatchedListing], ids_in_search: Collection[str]) -> list[str]:
    """Watched listings that are not in the search but whose status is in RECHECKED_STATUSES, sorted."""

def ids_to_fetch_again(
    watched: Mapping[str, WatchedListing], ids_in_search: Collection[str], card_changed_ids: Collection[str]
) -> set[str]:
    """Listings whose page must be fetched whatever its age: a changed card, a listing in the search whose stored
    status is not OPEN, and `ids_to_recheck`."""
```

A price is written in `old_value` / `new_value` as `str(price)` of the float (`"8000.0"`); `None` stays `None`. A price that goes from a number to `None` or back is a change. A deleted listing never seen before
(`previous is None`) still gives a NEW event with `new_value "deleted"`; `next_watched_listing` then stores
`price=None` and `content_hash=""`.

**New `tests/test_listing_watch.py`** (plain pure tests, pattern `tests/test_price_bands.py`). Cover every branch
named above: each code and an unknown code; `observe_listing` for an open listing, a sold one (`raw["status"]`
`"S"`), a moved one, a detail with no category id (not moved); `classify_changes`: new; nothing changed; status
only; price only; edit only; all three at once in the stated order; deleted keeps quiet about price and hash;
`old_value` / `new_value` of each kind; `next_watched_listing` for new, changed, deleted (keeps price, hash and
`first_seen_at`); `ids_to_recheck` (open and reserved out of the search yes; sold, deleted, inactive, moved no; an
open one in the search no); `ids_to_fetch_again` (the three sources, and nothing else).

Check: `.venv/bin/pytest tests/test_listing_watch.py -q`.

### Step 4: the three tables (SQLite I/O)

**`src/carousearch/storage.py`** (pattern: the `listing_facts` table and its two functions; `to_text` / `from_text`
for every timestamp; `with connection:` around writes). Add to `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS watched_listings (
    category_id     TEXT NOT NULL,   -- the category whose scrape watches the listing
    listing_id      TEXT NOT NULL,
    status          TEXT NOT NULL,   -- market.listing_watch.ListingStatus
    price           REAL,
    content_hash    TEXT NOT NULL,   -- market.hashing.listing_page_hash; "" for a listing never seen with a page
    first_seen_at   TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    PRIMARY KEY (category_id, listing_id)
);
CREATE TABLE IF NOT EXISTS listing_versions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id   TEXT NOT NULL,
    captured_at  TEXT NOT NULL,
    status       TEXT NOT NULL,
    price        REAL,
    content_hash TEXT NOT NULL,
    detail_json  TEXT NOT NULL       -- the ListingDetail as fetched
);
CREATE INDEX IF NOT EXISTS listing_versions_by_listing ON listing_versions (listing_id, id);
CREATE TABLE IF NOT EXISTS listing_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id TEXT NOT NULL,
    listing_id  TEXT NOT NULL,
    detected_at TEXT NOT NULL,       -- the same for every event of one run
    kind        TEXT NOT NULL,       -- market.listing_watch.ChangeKind
    old_value   TEXT,
    new_value   TEXT
);
CREATE INDEX IF NOT EXISTS listing_events_by_category ON listing_events (category_id, detected_at);
```

Functions, in a new `# --- category watch ---` section; none opens its own transaction except where stated, so
the caller can wrap a whole run in one:

```python
def load_watched_listings(connection, category_id: str) -> dict[str, WatchedListing]: ...
def save_watched_listing(connection, watched: WatchedListing) -> None:
    """Insert or replace the row (no transaction of its own)."""
def add_listing_version(connection, observation: ListingObservation, detail: ListingDetail, captured_at: datetime) -> None: ...
def add_listing_events(connection, events: Sequence[ListingEvent]) -> None: ...
def load_latest_listing_events(connection, category_id: str) -> list[ListingEvent]:
    """The events of the category's most recent run that logged any (the latest `detected_at`), oldest id first."""
def load_watched_listing_details(connection, category_id: str) -> list[tuple[WatchedListing, ListingDetail]]:
    """Every watched listing of the category that has a cached detail, with that detail (the page as last fetched),
    ordered by price (no price last), then listing id."""
```

Update the module docstring. `storage.py` may import from `market.listing_watch` (it already imports
`market.hashing` and `market.limits`); `listing_watch.py` must not import `storage`.

**New `tests/test_storage_watch.py`** (pattern: `tests/test_storage_listing_facts.py`). Cover: save then load a
watched listing (every field round-trips, timestamps timezone-aware); saving again replaces; rows of another
category are not loaded; versions accumulate and the latest one wins in `load_watched_listing_details`; a watched
listing with no version is left out of it; its ordering; events round-trip with `None` values; the latest events are
only those of the newest `detected_at` and only of the asked category; no events gives `[]`.

Check: `.venv/bin/pytest tests/test_storage_watch.py tests/test_storage.py -q`.

### Step 5: the scrape records changes (Carousell and SQLite I/O)

**`src/carousearch/market/category_scrape.py`**:

- `BandResult` gains `card_changed_ids: list[str]` (`outcome.summary.changed_ids`; `[]` for a band not walked).
- `DetailCounts` gains `deleted_ids: list[str]`.
- `CategoryScrape` gains `rechecked_ids: list[str]` (watched listings checked although out of the search) and
  `events: list[ListingEvent]`.
- `fetch_details(client, connection, listing_ids, detail_max_age, clock, progress=None, always_fetch=frozenset())`:
  an id in `always_fetch` skips the freshness check. The fetch becomes `raw = client.get_listing_raw(listing_id)`;
  when `status_from_code(listing_status_code(raw)) is ListingStatus.DELETED` the id goes to `deleted_ids` (counted
  as fetched, nothing cached); otherwise `parse_listing_detail_response(raw)` is cached as today. Error handling is
  unchanged.
- New:

```python
def record_listing_changes(
    connection, category_id: str, watched: Mapping[str, WatchedListing], checked_ids: Sequence[str],
    deleted_ids: Collection[str], clock,
) -> list[ListingEvent]:
    """Compare each checked listing with what the watch knew, and store the new state, a version of every changed
    page and the events. One transaction; one `detected_at` (a single `clock()` call) for the whole run."""
```

  For each id in `checked_ids`: deleted → `deleted_observation`; else the stored detail
  (`storage.load_cached_listing_detail(connection, listing_id, now, timedelta.max)`), and an id with none (its
  fetch failed) is skipped untouched; `classify_changes`; when there are events and a detail,
  `storage.add_listing_version`; always `storage.save_watched_listing(next_watched_listing(...))`.
- `scrape_category` becomes: collect ids → `watched = storage.load_watched_listings(...)` →
  `rechecked_ids = ids_to_recheck(watched, listing_ids)` → `fetch_details(listing_ids + rechecked_ids, ...,
  always_fetch=ids_to_fetch_again(watched, listing_ids, card_changed_ids))` → `record_listing_changes(...,
  checked_ids=listing_ids + rechecked_ids, deleted_ids=details.deleted_ids, ...)`.

**`tests/test_category_scrape.py`**, with a `deleted_detail_response()` helper added to `tests/scrape_examples.py`
(the fixture with `default_value` replaced as in step 1) and a `detail_response(listing_id, status="L", price=None,
description=None)` extension. Cover: a first run logs one `new` event per listing, stores one version each and a
watched row each; a second run with the same answers logs nothing, stores no version, and updates
`last_checked_at`; a listing gone from the search is fetched although its detail is fresh, and `S` gives a
`status_changed` open → sold event and a version; a deleted one gives open → deleted, no version, price kept; a
sold listing is not fetched again on the next run; a reserved one is; a listing back in the search after being
reserved is fetched and logs reserved → open; a changed card price makes the listing be fetched although fresh and
logs `price_changed`; a description change found on an aged detail logs `edited`; a failed detail leaves the
watched row untouched; `always_fetch` and `deleted_ids` in `fetch_details` directly.

Check: `.venv/bin/pytest tests/test_category_scrape.py -q`.

### Step 6: the report shows the changes (pure)

**`src/carousearch/market/scrape_report.py`**: `render_scrape_report` gains, after the `Details:` line (which now
also says `, N deleted` when there are any, and `N listings out of the search checked` on its own line when
`rechecked_ids` is not empty):

```
Changes since the last run
New                 25
Price changed       12
Edited               7
Now reserved         3
Now sold             5
Now deleted          4
```

One `Now <status>` line per status that `status_changed` events moved to, in `ListingStatus` order; a line whose
count is 0 is left out; with no events at all the section is the single line `Changes since the last run: none`.

**`tests/test_scrape_report.py`**: every line kind, zero lines left out, no events, the two new detail texts. Update
the existing tests' `CategoryScrape` / `BandResult` / `DetailCounts` builders for the new fields.

Check: `.venv/bin/pytest tests/test_scrape_report.py -q`.

### Step 7: the CSV files (pure rows, two writers)

**`src/carousearch/market/scrape_export.py`**:

- `export_row(detail, status: ListingStatus)`: the `status` column now holds the status word (it held Carousell's
  code); a new fixed column `status_updated_at` right after it holds `raw["status_updated"]`.
- `write_listings_csv(path, listings: Sequence[tuple[WatchedListing, ListingDetail]])`.
- New `CHANGE_COLUMNS = ("detected_at", "change", "old_value", "new_value")` and
  `write_changes_csv(path, events: Sequence[ListingEvent], listings: Sequence[tuple[WatchedListing, ListingDetail]])`:
  one row per event, `CHANGE_COLUMNS` then the listing's fixed and display columns (same as the main file); an
  event whose listing has no stored version (deleted before it was ever seen with a page) gets the change columns
  and `listing_id` only.

**`tests/test_scrape_export.py`**: update for the new signature; the status word and `status_updated_at`; the
changes file's header, one row per event, a listing with two events appears twice, the event without a version.

Check: `.venv/bin/pytest tests/test_scrape_export.py -q`.

### Step 8: the command

**`src/carousearch/cli.py`**: `--detail-max-age-hours` default 168 (help text unchanged otherwise). After
`scrape_category`: `listings = storage.load_watched_listing_details(connection, category_id)`; the main CSV is
written from it; the changes CSV goes beside it as `<main file's stem>-changes.csv` from `scrape.events`. Output
after the report: `Wrote <n> listings to <path>` and `Wrote <n> changes to <path>`.

**`tests/test_cli_scrape.py`**: update; add: a first run writes both files and the changes file has one `new` row
per listing; a second identical run writes a changes file with only its header and prints
`Changes since the last run: none`; a sold listing stays in the main file with status `sold`.

Check: `.venv/bin/pytest tests/test_cli_scrape.py tests/test_cli.py -q`.

### Step 9: docs

README `### scrape` (the watch, the statuses, the two files, the new default and what is always fetched, the cost
of a daily run); CLAUDE.md (`storage.py` and `market/` rows, test count); `docs/CAROUSELL_ACCESS_NOTES.md` section
`## 12. Listings that left the search (2026-12-26)` with section 1's table; `docs/ROADMAP.md` status paragraph;
`docs/NEXT_STEPS.md` 4.12 (built; not built: likes and want counts over time, a schedule, backfilling listings
that left before the first watched run, the market price table that will read `watched_listings`).

### Step 10: gates

```bash
.venv/bin/pytest -q              # expect: 1485 + the new tests passed, 1 deselected
.venv/bin/ruff check src tests   # expect: All checks passed!
```

One run of each; never two test processes at once (WSL).

## 5. Review corrections (2026-12-26)

Four changes were made after the first build, all folded into the text above: the main CSV reads the detail cache,
`moved` applies only out of the search, `ids_with_another_price` adds card-price mismatches to the always-fetched
set, and the first progress line reads "N listings to check; fetching their pages".

## 6. Not in this change

- No live Carousell request by the builder. The orchestrating session runs the first watched scrape.
- No history of likes or want counts, no schedule, no web page, no model call, no market price table.
- No backfill from the 2026-12-01 sweep: the watch starts with the first run after this change.
