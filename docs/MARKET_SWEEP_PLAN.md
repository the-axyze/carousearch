# Market sweep plan

Written 2026-12-01 on `feature/price-tracker` (PR #8). The owner asked for "a full sweep of the market" of one
sub-category instead of one keyword search per item, grouped afterwards, "so we can ensure that all the listings have
been taken into account".

A sweep needs no new machinery to fetch: a tracker spec whose searches have a category and no query already harvests
a whole category (measured 2026-12-01: 2,580 listings through three price bands; 150 read; the item field, a 60-value
enum, grouped them well). What is missing is on the page:

1. a third grouping level, so a sweep can be split by item first and then shown as today's page per item;
2. a list of the listings the keep rule set aside, so every harvested listing can be seen somewhere;
3. bars that survive one absurd price (a S$999,999 placeholder was in the sweep).

Nothing here reaches Carousell or a model. `track`, the stored data and existing two-field trackers do not change.

## 1. What the pages become

```
/prices/<name>                    a tracker with three group_by fields: the index, one bar per first-field group
Title
1,902 listings · 610 excluded · 68 not read yet · updated 1 Dec 15:10      <- "610 excluded" is a link
[Refresh]
item        n     0    5k    10k   15k    Low to high            Median
Item A     212    ▐███│██████▌            S$3,500 to S$9,888     S$6,500   <- the label links to ?group=Item A
Item B     140    ...
unknown      9

/prices/<name>?group=Item A       today's page for that group: chips (second field), bars (third field), posts
‹ Title
Title · Item A
212 listings · 31 excluded
[V1 3] [V2 4] [V3 54] ...
...

/prices/<name>/excluded[?group=Item A]
‹ Title
Excluded 610
several units     S$1,000   <title, a link>
not for sale      S$40      ...
```

A tracker with one or two `group_by` fields looks as it does today, plus the excluded link and the fenced scale.

## 2. Decisions (binding)

| Decision | Reason |
|---|---|
| `group_by` may name three fields. With three, the first splits the tracker: the page without `?group=` is an index of its groups, and `?group=<key>` shows that group by the other two fields | The page for one group is exactly today's page, so nothing about it is rebuilt |
| The group's report is `price_range_report` over a copy of the spec with `group_by[1:]` and only the listings whose first-field value is the group | One pure function; no second report type |
| The index is a `SectionView` without a label and without posts; its bars link to the groups | The same markup and styles draw it |
| Index rows are sorted by count, largest first, "unknown" last | The owner looks for the common items first |
| A text (`str`) field groups without regard to case or spacing: `"v3"`, `" V3 "` and `"V3"` are one group, shown as `V3` | A free-text field read by a model varies in case and spacing |
| The scale's top is fenced: `min(maximum, p75 + 3 × (p75 − p25))` when the quartiles differ; a bar past the fence is cut at the track's end, its numbers beside it stay exact | One placeholder price must not flatten every bar |
| The excluded page lists every read listing the keep rule did not match, with the keep field's value | "Excluded" is the model's judgement; the owner must be able to check it |
| `carousearch track` prints the first two levels of a three-field tracker, as its report already does | The CLI is not what the owner uses for this; no change |

No item knowledge: no file in this plan except `docs/examples/market_sweep.example.json` (already written, untracked;
commit it in step 6, do not edit it) may name a kind of item, a brand or a domain term. Tests use the neutral fields of
`tests/test_price_ranges.py` (`kind`, `variant`, `expiry`), plus a neutral text field `item` where a third field is
needed.

## 3. Steps

One commit per step, in order. Run only the named test files while building; the whole suite once at step 7.

### Step 1: three group fields, text groups, one group's report, excluded listings (pure)

**`src/carousearch/market/tracker_spec.py`**: `group_by: list[str] = Field(min_length=1, max_length=3)`, comment
`# field names; a date field groups by month; with three, the first splits the tracker into groups`. Update the
module docstring where it describes `group_by`.

**`src/carousearch/market/price_ranges.py`**:

```python
def group_value(field: FieldSpec, value: Any) -> str:
    """The group a fact value falls in: a date field by month ("YYYY-MM"), a text field in capitals with single
    spaces, a missing value "unknown"."""
    if value is None:
        return UNKNOWN_KEY
    if field.type == "date":
        return str(value)[:7]
    if field.type == "str":
        return " ".join(str(value).split()).upper() or UNKNOWN_KEY
    return str(value)


def has_group_index(spec: TrackerSpec) -> bool:
    """A spec with three group_by fields: its first field splits the tracker into groups shown one at a time."""
    return len(spec.group_by) == 3


def listings_in_group(spec: TrackerSpec, tracked: Sequence[TrackedListing], group_key: str) -> list[TrackedListing]:
    """The read listings whose value of the first group_by field falls in `group_key`."""


def group_report(
    spec: TrackerSpec, tracked: Sequence[TrackedListing], group_key: str, now: datetime
) -> PriceRangeReport:
    """The report of one group of the first group_by field, grouped by the remaining fields. Its counts are the
    group's own; its spec is a copy of `spec` with the first group_by field left out."""
    narrowed = spec.model_copy(update={"group_by": spec.group_by[1:]})
    return price_range_report(narrowed, listings_in_group(spec, tracked, group_key), now)


def excluded_listings(spec: TrackerSpec, tracked: Sequence[TrackedListing]) -> list[TrackedListing]:
    """The read listings the keep rule did not match, de-duplicated by id, ordered by the keep field's group value
    and then by price (no price last). Empty without a keep rule."""
```

Update the module docstring (three fields; what the report does with the third: nothing, it groups by the first two).

**`tests/test_price_ranges.py`** (pattern: its existing tests and helpers): `group_value` for a text field
(`" v3 "` → `"V3"`, `"a  b"` → `"A B"`, `""` → `"unknown"`); a spec with three `group_by` fields validates and one
with four does not (in `tests/test_tracker_spec.py`, pattern: its validation tests); `has_group_index`;
`listings_in_group` (unread listings are in no group; a null value is in `"unknown"`); `group_report` (sections are
the second field's groups, ranges the third's months, counts are the group's own, `report.spec.group_by` has two
names); `excluded_listings` (only read listings that fail the keep rule; order; empty without a keep rule; a
duplicate id once).

Done when: `.venv/bin/pytest tests/test_price_ranges.py tests/test_tracker_spec.py -q` passes;
`.venv/bin/ruff check src tests` prints "All checks passed!".

### Step 2: a fenced, clamped scale (pure)

**`src/carousearch/web/price_bars.py`**:

```python
FENCE_SPREADS = 3  # the scale's top is at most this many interquartile ranges above the upper quartile


def fenced_maximum(stats: PriceStats) -> float:
    """The highest price the scale should reach: the maximum, or the upper quartile plus FENCE_SPREADS interquartile
    ranges when that is lower and the quartiles differ."""
    spread = stats.p75 - stats.p25
    if spread <= 0:
        return stats.maximum
    return min(stats.maximum, stats.p75 + FENCE_SPREADS * spread)
```

`scale_percent` clamps its result to 0 through 100 (`min(100.0, max(0.0, ...))` before rounding). Nothing else in the
file changes.

**`tests/test_price_bars.py`**: `fenced_maximum` (the maximum when the quartiles are equal; the maximum when it is
inside the fence; the fence when one price is far above); `scale_percent` of a price above `scale.high` is 100 and
below `scale.low` is 0; `range_bar` of statistics whose maximum is past the scale ends at 100.

Done when: `.venv/bin/pytest tests/test_price_bars.py -q` passes; ruff clean.

### Step 3: the view models (pure)

**`src/carousearch/web/price_view_models.py`**.

```python
GROUP_PARAMETER = "group"


@dataclass(frozen=True)
class CountPart:  # one part of the counts line
    text: str   # "38 excluded"
    url: str    # where it links to; "" for plain text


@dataclass(frozen=True)
class BarRow:
    label: str
    href: str     # "#group-2029" (this page's posts of the group) or a group's page
    count: int
    bar: RangeBar
    range: str
    median: str


@dataclass(frozen=True)
class TrackerPageView:
    title: str
    counts: list[CountPart]
    chips: list[SectionChip]
    section: SectionView | None


@dataclass(frozen=True)
class ExcludedRow:
    reason: str   # the keep field's value as words ("several units"); "unknown" for none
    price: str
    title: str
    url: str


@dataclass(frozen=True)
class ExcludedPageView:
    count: int
    rows: list[ExcludedRow]


def tracker_page_view(
    report: PriceRangeReport, updated_at: datetime | None, section_key: str | None, group_key: str | None = None
) -> TrackerPageView
def index_section_view(report: PriceRangeReport) -> SectionView
def count_parts(report: PriceRangeReport, updated_at: datetime | None, excluded_url: str) -> list[CountPart]
def excluded_url(name: str, group_key: str | None) -> str
def group_url(name: str, group_key: str) -> str
def excluded_page_view(spec: TrackerSpec, excluded: Sequence[TrackedListing]) -> ExcludedPageView
```

- `BarRow.anchor` becomes `href`: `f"#{group_anchor(key)}"` for the bars of a section (as today, with the `#`).
- `count_parts` replaces `counts_line`: the same parts in the same order, each a `CountPart`; only the
  "N excluded" part has a URL, and only when N > 0.
- `excluded_url`: `f"{tracker_url(name)}/excluded"`, plus `?group=<key>` (urlencode) when a group is given.
  `group_url`: `f"{tracker_url(name)}?{urlencode({GROUP_PARAMETER: group_key})}"`.
- `tracker_page_view`: when `has_group_index(report.spec)` it returns the index: `chips=[]`,
  `section=index_section_view(report)`, or `section=None` when the report has no section. Otherwise today's view;
  `group_key`, when given, is added to every chip's URL (`urlencode({GROUP_PARAMETER: group_key, SECTION_PARAMETER:
  section.key})`) and to the excluded link.
- `index_section_view`: `label=""`, `summary=""`, `column=field_heading(report.spec.group_by[0])`, `posts=[]`; one
  `BarRow` per report section, sorted by `stats.count` descending with the "unknown" section last (ties keep the
  report's order); `label=month_label(section.key)`, `href=group_url(report.spec.name, section.key)`; every bar on
  one scale built from the statistics of all the sections' listings together.
- Both the index and `section_view` build their scale with `price_scale(stats.minimum, fenced_maximum(stats))`.
- `excluded_page_view`: one row per listing in the order given; `reason` is the keep field's value with
  underscores as spaces (`field_heading` does this already), `"unknown"` for a null value.

**`tests/test_web_prices.py`**, view-model section: adapt the existing tests to `href` and `count_parts`; add: the
excluded part has the URL only when the count is above 0; a three-field report gives the index (no chips, rows
sorted by count with "unknown" last, each `href` a group URL with the key encoded, no posts); with `group_key` the
chips' URLs carry both parameters; a section whose maximum is far above the rest still has bars that differ (the
fence); `excluded_page_view` rows (reason as words, null as "unknown").

Done when: `.venv/bin/pytest tests/test_web_prices.py -q -k "<an expression selecting the pure tests>"` passes (the
page tests in that file fail until step 4: do steps 3 and 4 back to back and say so in the step 3 commit message);
ruff clean.

### Step 4: the group parameter and the index on the tracker's page

**`src/carousearch/web/price_routes.py`**:

- `LoadedTracker` gains `spec: TrackerSpec` (the tracker's own spec, with all its group fields).
- `load_tracker_report(data_dir, name, model_name, now, group_key=None)`: when the spec `has_group_index` and
  `group_key` is given, the report is `group_report(spec, tracked, group_key, now)`; otherwise as today. Split the
  loading of the tracked listings into one helper both this and step 5's loader use.
- `tracker_page` takes `group: Annotated[str | None, Query(max_length=80)] = None` and passes it on. A `group` for a
  spec without a group index is ignored (`group_key = group if has_group_index(tracker.spec) else None`). Context
  additions: `"back_url": tracker_url(name) if group_key else ""`; the heading is
  `f"{spec.title} · {month_label(group_key)}"` with a group.
- The `/prices` list (`load_tracker_summaries`, `tracker_row`) is unchanged.

**`src/carousearch/web/templates/price_tracker.html`**:

- Above the heading: `{%- if back_url %}<p class="prices-back"><a href="{{ back_url }}">‹ {{ title }}</a></p>{%- endif %}`
  where `title` is the tracker's title (add it to the context as `"title"`).
- The counts line renders the parts: each part its text, as a link when it has a URL, joined by " · ".
- The section heading shows only when `section.label` is not empty; the Posts heading and list only when
  `section.posts` is not empty.
- `href="#{{ row.anchor }}"` becomes `href="{{ row.href }}"`.

**`src/carousearch/web/static/app.css`**, prices block: `.prices-back { margin: 0 0 6px; font-size: 13.5px; }`.

**`tests/test_web_prices.py`**, page tests (pattern: the existing page tests; a second seeded spec with three
`group_by` fields: add a text field `item` to the neutral spec and item values to the seeded facts): the
three-field tracker's page shows one bar row per item with a link to `?group=<item>` and no posts; `?group=<item>`
shows that item's chips, bars and posts, the back link and the heading with the item; chips there keep the group in
their links; `?group=nope` answers 200 with no section; a two-field tracker ignores `?group=`; the counts line
links "excluded" to the excluded page.

Done when: `.venv/bin/pytest tests/test_web_prices.py tests/test_web_tracker_routes.py -q` passes; ruff clean.

### Step 5: the excluded page

**`src/carousearch/web/price_routes.py`**:

```python
@router.get("/prices/{name}/excluded", response_class=HTMLResponse)
async def tracker_excluded_page(
    request: Request, services: Services, name: TrackerName,
    group: Annotated[str | None, Query(max_length=80)] = None,
) -> HTMLResponse:
    """The listings the tracker's keep rule set aside, with the value that set each aside; one group's with `group`."""
```

A loader beside `load_tracker_report` returns the spec and `excluded_listings(spec, tracked)`, narrowed first with
`listings_in_group` when the spec has a group index and a group is given. Unknown tracker: 404 with
`UNKNOWN_TRACKER_MESSAGE` (as `tracker_page`); a loader failure: the calm message, 500. Declare this route before
`/prices/{name}/job` is not required (the paths differ), but keep the routes in the file's GET order.

**New file `src/carousearch/web/templates/price_excluded.html`** (pattern: `price_tracker.html`'s header and error
handling):

```html
  <p class="prices-back"><a href="{{ back_url }}">‹ {{ title }}</a></p>
  <h2 class="prices-heading">Excluded <span class="muted">{{ view.count }}</span></h2>
  <ul class="prices-posts">
    {%- for row in view.rows %}
    <li class="prices-post">
      <span class="prices-post-when">{{ row.reason }}</span>
      <span class="prices-money">{{ row.price }}</span>
      <a href="{{ row.url }}" target="_blank" rel="noopener noreferrer">{{ row.title }}</a>
    </li>
    {%- endfor %}
  </ul>
```

`back_url` is the group's page when a group is given, else the tracker's page.

**`tests/test_web_prices.py`**: the excluded page lists the seeded excluded listings with their reason as words, price
and listing URL; with `?group=` only that group's; an unknown tracker is 404; a title with `<` is escaped; a tracker
without a keep rule shows "Excluded 0" and no rows.

Done when: `.venv/bin/pytest tests/test_web_prices.py -q` passes; ruff clean.

### Step 6: docs

- `README.md`, "Price tracker": a short "Sweeping a whole category" part: a spec whose searches have a category and no
  query, split into price bands when one search would pass the page limit; three `group_by` fields and what the page
  does with them; the excluded page; the fenced scale; that `track` prints the first two levels. Point to
  `docs/examples/market_sweep.example.json`.
- `CLAUDE.md`: the `market/` and `web/` rows where they describe `price_ranges` and the `/prices` pages.
- `docs/NEXT_STEPS.md` (section 4.10) and `docs/ROADMAP.md` (dated status history): this plan's file name, what was
  built, and the measured sweep (2,580 listings in three searches; 150 read in the trial).
- Commit `docs/examples/market_sweep.example.json` as it is.

Done when: `grep -n "MARKET_SWEEP_PLAN\|market_sweep.example" README.md CLAUDE.md docs/NEXT_STEPS.md docs/ROADMAP.md`
shows the new lines.

### Step 7: whole suite

`.venv/bin/pytest` once (1397 before this plan, 1 deselected) and `.venv/bin/ruff check src tests`. Put the new
count where the old one is in `CLAUDE.md` and `docs/NEXT_STEPS.md`.

## 4. Not in this plan

Drafting a sweep's item list from the page (the Add form copies a template's fields as before); merging or renaming
groups on the page; sorting or filtering posts; a cap on listing pages above `max_new_details`; a schedule; reading
photos.
