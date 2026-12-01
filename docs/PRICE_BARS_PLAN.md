# Price bars plan

Written 2026-12-01 on `feature/price-tracker` (PR #8). Replaces the dot chart on `/prices/{name}` (built the same day
from `docs/PRICE_CHART_PLAN.md`): the owner found it "hard to even look at" and chose, from three mock-ups, "bars on
top, list below". Nothing here reaches Carousell or a model; the spec format, `track` and the stored data do not
change.

## 1. What the page becomes

```
Yamaha R15
83 listings · 38 excluded · updated 1 Dec 10:27

[M 5] [V1 3] [V2 4] [V3 54] [V4 14] [unknown 3]          <- chips: links, one section shown at a time

V3  54 · S$3,500 to S$9,888

coe expiry  n     2k    4k    6k    8k    10k    Low to high          Median
2027        2        ▐█▌                         S$3,500 to S$4,000
2028        7        ▐████│███▌                  S$3,800 to S$6,588   S$5,500
2029       28              ▐█│█████████▌         S$5,800 to S$9,288   S$6,500
unknown     3        ...

Posts  54
Nov 2027   11 mo   S$3,500   <title, a link to the listing>
Dec 2027   12 mo   S$4,000   ...
```

## 2. Decisions (binding)

| Decision | Reason |
|---|---|
| One section at a time, picked by chips that are plain links (`?section=<key>`) | The page is rendered by the server; no script is needed, and the address can be bookmarked |
| The default section is the one with the most kept listings (the first of them on a tie) | That is the one the owner most likely wants |
| Bars per **bar group**: the year of a month key (`"2029-06"` → `"2029"`), any other key as it is | Most months hold 1 to 3 listings; a year holds enough for a range. The posts under the bars still show the month |
| A bar runs from the group's lowest to its highest price; a tick marks the median when the group has 3 or more prices | With 1 or 2 prices a median says nothing new |
| The price scale is per section: from a round number at or below its lowest price to one at or above its highest | The bars use the whole width; a range bar shows position, so it does not need a zero baseline |
| The bar's numbers are written beside it ("Low to high", "Median") | No hover is needed to read a value |
| Bars are drawn as SVG with percent x attributes | The templates have no inline `style` attributes; keep it so |
| The dot chart is removed completely: `web/price_chart.py`, its partial, its script block, its styles, its tests and its plan file | The owner rejected it; dead code is not kept |
| The month tables (low, median, high per month) leave the page | The bars and the posts replace them. `carousearch track` still prints them |

No item knowledge: no file in this plan may name a kind of item, a brand or a domain term. Tests use the neutral
fields of `tests/test_price_ranges.py` (`variant` A/B, `expiry`).

## 3. Steps

One commit per step, in order. Run only the named test files while building; the whole suite once at step 5.

### Step 1: the price scale and bar positions (pure)

**New file** `src/carousearch/web/price_bars.py`. Pattern: `src/carousearch/web/price_view_models.py` (docstring that
says it is pure, frozen dataclasses with a one-line comment, small functions). Move `price_tick_label` here from
`web/price_chart.py` unchanged; base `scale_step` on that file's `price_step`.

```python
MAX_SCALE_STEPS = 5
MEDIAN_MINIMUM_COUNT = 3  # a median tick needs at least this many prices


@dataclass(frozen=True)
class PriceScale:  # the price range a section's bars are drawn against
    low: int   # a multiple of step, at or below the lowest price
    high: int  # a multiple of step above low, at or above the highest price
    step: int


@dataclass(frozen=True)
class ScaleTick:
    percent: float  # position along the track, 0 to 100
    label: str      # "2k"
    anchor: str     # SVG text-anchor: "start" for the first tick, "end" for the last, else "middle"


@dataclass(frozen=True)
class RangeBar:  # one group's bar, in percent of the track
    left: float            # the lowest price
    right: float           # the highest price; equal to left for a single price
    median: float | None   # None with fewer than MEDIAN_MINIMUM_COUNT prices


def price_scale(lowest: float, highest: float) -> PriceScale
def scale_step(span: float) -> int
def scale_ticks(scale: PriceScale) -> list[ScaleTick]
def scale_percent(price: float, scale: PriceScale) -> float
def range_bar(stats: PriceStats, scale: PriceScale) -> RangeBar
def price_tick_label(value: int) -> str
```

- `scale_step(span)`: the smallest of 1, 2, 5 × 10^n with `step * MAX_SCALE_STEPS >= span`.
- `price_scale`: `step = scale_step(highest - lowest or highest or 1)` (one price: the step comes from the price
  itself; price 0: step 1). `low = floor(lowest / step) * step`. `high = max(ceil(highest / step) * step, low + step)`.
- `scale_percent`: `round((price - scale.low) / (scale.high - scale.low) * 100, 2)`.
- `scale_ticks`: one per multiple of `step` from `low` to `high` inclusive.
- `range_bar`: `left = scale_percent(stats.minimum)`, `right = scale_percent(stats.maximum)`,
  `median = scale_percent(stats.median)` when `stats.count >= MEDIAN_MINIMUM_COUNT`, else None.

**New file** `tests/test_price_bars.py`. Cover, as small tables where it fits:

1. `price_scale(3500, 9888)` is low 2000, high 10000, step 2000; ticks 2k, 4k, 6k, 8k, 10k at 0, 25, 50, 75, 100 with
   anchors start, middle, middle, middle, end.
2. One price: `price_scale(6000, 6000)` is low 6000, high 8000, step 2000. `price_scale(0, 0)` is low 0, high 1.
3. `price_scale(10777, 14000)` is low 10000, high 14000, step 1000.
4. `range_bar`: left and right from minimum and maximum; equal for one price; median None for counts 1 and 2 and a
   percent for count 3.
5. `price_tick_label`: the table already in `tests/test_price_chart.py`.

Done when: `.venv/bin/pytest tests/test_price_bars.py -q` passes; `.venv/bin/ruff check src tests` clean.
(`price_chart.py` still exists and still has its own copy of `price_tick_label` after this step; step 3 removes it.)

### Step 2: the page's view models (pure)

**`src/carousearch/web/price_view_models.py`**: replace `ListingLink`, `PriceRow`, `SectionView`, `TrackerPageView`,
`section_view` and `price_row` with the models below. `TrackerRow`, `tracker_row`, `counts_line`, `field_heading`,
`month_label`, `format_updated`, `whole_dollars` and the constants stay as they are.

```python
SECTION_PARAMETER = "section"


@dataclass(frozen=True)
class SectionChip:  # a link to one section of the tracker's page
    label: str
    count: int
    url: str        # "/prices/<name>?section=<key>", the key URL-encoded (urllib.parse.urlencode)
    selected: bool


@dataclass(frozen=True)
class BarRow:  # one bar group of the shown section
    label: str    # "2029", "unknown", or the second field's value; "all" when the tracker groups by one field
    anchor: str   # "group-2029": the id of this group's first post
    count: int
    bar: RangeBar
    range: str    # "S$5,800 to S$9,288"; "S$6,000" when lowest and highest are equal
    median: str   # "S$6,500"; "" when the bar has no median tick


@dataclass(frozen=True)
class PostRow:  # one listing of the shown section
    anchor: str   # "group-2029" on the first post of its bar group, else ""
    when: str     # "Jun 2029", or the second field's value; "" when the tracker groups by one field
    months: str   # "30 mo" for a month key, else ""
    price: str
    title: str
    url: str


@dataclass(frozen=True)
class SectionView:  # the one section the page shows
    label: str
    summary: str   # "54 · S$3,500 to S$9,888"
    column: str    # the second group_by field's name, as words; "" when the tracker groups by one field
    ticks: list[ScaleTick]
    bars: list[BarRow]
    posts: list[PostRow]


@dataclass(frozen=True)
class TrackerPageView:
    title: str
    counts: str
    chips: list[SectionChip]      # empty when the report has fewer than two sections
    section: SectionView | None   # None when the report has no section


def tracker_page_view(report: PriceRangeReport, updated_at: datetime | None, section_key: str | None) -> TrackerPageView
def shown_section(sections: Sequence[PriceRangeSection], section_key: str | None) -> PriceRangeSection | None
def bar_group_key(key: str) -> str
```

- `shown_section`: the section whose `key == section_key`; otherwise the section with the highest `stats.count`
  (the first on a tie); None for no sections.
- `bar_group_key`: `key[:4]` when `MONTH_KEY` matches, else `key`.
- Bar groups of a section with ranges: consecutive ranges with the same `bar_group_key`, in the report's order (keys
  are already sorted, "unknown" last). Each group's listings are its ranges' listings; its statistics are
  `market.analysis.price_stats` over their prices. A section without ranges has one group labelled `ALL_ROW_LABEL`
  with the section's own statistics and listings.
- `anchor`: `f"group-{bar_group_key}"`, with every character outside `[A-Za-z0-9-]` replaced by `-`
  (`re.sub`); `"group-all"` for the single group.
- Posts: the section's listings group by group, range by range, in the report's order (price ascending within a
  range). `when = month_label(range.key)`; `months` as `price_row` builds it today.
- The scale is `price_scale(section.stats.minimum, section.stats.maximum)`; every bar of the section uses it.
- Keep each function under about 15 lines; split helpers (`bar_row`, `post_rows`, `section_chips`, `bar_groups`).

**`tests/test_web_prices.py`**: replace the two view-model tests at the end of the file
(`test_two_field_grouping_has_a_row_per_range_with_months`, `test_one_field_grouping_has_one_all_row_per_section`)
with tests for: chips (labels, counts, URLs with an encoded key, which one is selected by default and with a key,
none for one section); an unknown `section_key` falls back to the largest section; bar groups by year (two months of
one year make one bar with the summed count; "unknown" stays its own last group); `range` text for one price;
`median` text empty below 3 prices; posts in order with `when`, `months` and the anchor only on each group's first
post; one-field grouping gives one "all" bar and posts with an empty `when`.

The page tests in that file will fail until step 3: in this step run only
`.venv/bin/pytest tests/test_web_prices.py -q -k "view or chip or bar or post or section"` if those names select the
new tests, otherwise name them so one `-k` expression does. Do steps 2 and 3 back to back and say in the step 2
commit message that the page follows in the next commit.

### Step 3: the page, and the dot chart's removal

**`src/carousearch/web/price_routes.py`**, `tracker_page`: take the query parameter
`section: Annotated[str | None, Query(max_length=60)] = None`, pass it to `tracker_page_view`, and drop the `chart`
context key and the `price_chart` import.

**`src/carousearch/web/templates/price_tracker.html`**: the body after the counts line becomes

```html
  {%- if view.chips %}
  <nav class="prices-chips" aria-label="Group">
    {%- for chip in view.chips %}
    <a class="prices-chip{% if chip.selected %} is-selected{% endif %}" href="{{ chip.url }}"{% if chip.selected %} aria-current="true"{% endif %}>{{ chip.label }} <span class="muted">{{ chip.count }}</span></a>
    {%- endfor %}
  </nav>
  {%- endif %}
  {%- if view.section %}
  {%- set section = view.section %}
  <section class="prices-section">
    <h3 class="prices-section-heading">{{ section.label }} <span class="muted">{{ section.summary }}</span></h3>
    <div class="prices-bars">
      <div class="prices-bar-row prices-bar-head">
        <span class="prices-bar-label">{{ section.column }}</span><span class="prices-bar-count">n</span>
        <svg class="prices-bar-track" width="100%" height="16" aria-hidden="true">
          {%- for tick in section.ticks %}
          <text class="prices-bar-tick" x="{{ tick.percent }}%" y="12" text-anchor="{{ tick.anchor }}">{{ tick.label }}</text>
          {%- endfor %}
        </svg>
        <span class="prices-bar-range">Low to high</span><span class="prices-bar-median">Median</span>
      </div>
      {%- for row in section.bars %}
      <div class="prices-bar-row">
        <a class="prices-bar-label" href="#{{ row.anchor }}">{{ row.label }}</a><span class="prices-bar-count">{{ row.count }}</span>
        <svg class="prices-bar-track" width="100%" height="16" role="img" aria-label="{{ row.range }}">
          <line class="prices-bar-rail" x1="0" x2="100%" y1="8" y2="8"/>
          <line class="prices-bar" x1="{{ row.bar.left }}%" x2="{{ row.bar.right }}%" y1="8" y2="8"/>
          {%- if row.bar.median is not none %}
          <line class="prices-bar-middle" x1="{{ row.bar.median }}%" x2="{{ row.bar.median }}%" y1="0" y2="16"/>
          {%- endif %}
        </svg>
        <span class="prices-bar-range">{{ row.range }}</span><span class="prices-bar-median">{{ row.median }}</span>
      </div>
      {%- endfor %}
    </div>
    <h3 class="prices-section-heading">Posts <span class="muted">{{ section.posts|length }}</span></h3>
    <ul class="prices-posts">
      {%- for post in section.posts %}
      <li class="prices-post"{% if post.anchor %} id="{{ post.anchor }}"{% endif %}>
        <span class="prices-post-when">{{ post.when }}{% if post.months %} <span class="muted prices-months">{{ post.months }}</span>{% endif %}</span>
        <span class="prices-money">{{ post.price }}</span>
        <a href="{{ post.url }}" target="_blank" rel="noopener noreferrer">{{ post.title }}</a>
      </li>
      {%- endfor %}
    </ul>
  </section>
  {%- endif %}
```

The bar is a thick line with round caps, so a group with one price (left equal to right) still shows, as a dot.

**Delete**: `src/carousearch/web/price_chart.py`, `src/carousearch/web/templates/partials/price_chart.html`,
`tests/test_price_chart.py`, `docs/PRICE_CHART_PLAN.md`, the chart tests in `tests/test_web_prices.py`, and the whole
price chart block of `src/carousearch/web/static/app.js` (the tooltip and the chips); restore that file's header
comment to what it was before the chart ("... and outreach's Send button count.").

**`src/carousearch/web/static/app.css`**:

- Rename the token `--chart-dot` to `--chart-mark` in both places it is set (values unchanged: `#2563eb` light,
  `#338ced` dark). Delete the whole `/* --- price chart --- */` block.
- In the prices block delete the rules nothing uses any more (`.prices-table`, `.prices-row`, `.prices-head`,
  `.prices-group…`, `.prices-listings…`, and their lines in the 640px block; keep `.prices-months`' two rules and
  `.prices-money`). Check each class with `grep -rn` over `templates/` before deleting it.
- Add:
  - `.prices-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 20px; }`
  - `.prices-chip { padding: 4px 10px; font-size: 13px; color: inherit; text-decoration: none; border: 1px solid var(--border-strong); border-radius: 999px; }`
  - `.prices-chip.is-selected { background: var(--accent-soft); border-color: var(--accent-border); }`
  - `.prices-bars { font-size: 13.5px; font-variant-numeric: tabular-nums; margin-bottom: 28px; }`
  - `.prices-bar-row { display: grid; grid-template-columns: 5.5rem 2.5rem minmax(0, 1fr) 12rem 5.5rem; gap: 10px; align-items: center; padding: 7px 8px; border-bottom: 1px solid var(--border); }`
  - `.prices-bar-head { color: var(--muted); font-weight: 600; }`
  - `.prices-bar-track { display: block; overflow: visible; }`
  - `.prices-bar-tick { fill: var(--muted); font-size: 11px; font-weight: 400; }`
  - `.prices-bar-rail { stroke: var(--border); stroke-width: 1; }`
  - `.prices-bar { stroke: var(--chart-mark); stroke-width: 10; stroke-linecap: round; }`
  - `.prices-bar-middle { stroke: var(--text); stroke-width: 2; }`
  - `.prices-bar-range, .prices-bar-median { white-space: nowrap; }`
  - `.prices-posts { margin: 0; padding: 0; list-style: none; font-size: 13.5px; font-variant-numeric: tabular-nums; }`
  - `.prices-post { display: grid; grid-template-columns: 9.5rem 5.5rem minmax(0, 1fr); gap: 10px; padding: 7px 8px; border-bottom: 1px solid var(--border); scroll-margin-top: 12px; }`
  - `.prices-post:target { background: var(--accent-soft); }`
- In the 640px block:
  - `.prices-bar-row { grid-template-columns: auto auto minmax(0, 1fr); grid-template-areas: "label count range" "track track track"; gap: 4px 8px; padding: 9px 4px; }`
    with `grid-area` set on `.prices-bar-label` (label), `.prices-bar-count` (count), `.prices-bar-range` (range,
    `text-align: right`) and `.prices-bar-track` (track); `.prices-bar-median { display: none; }` (the tick on the bar
    shows it); in the head row only the track shows (`.prices-bar-head > span { display: none; }`).
  - `.prices-post { grid-template-columns: minmax(0, 1fr) auto; padding: 9px 4px; }` with the link on its own second
    line (`.prices-post a { grid-column: 1 / -1; }`).

**`tests/test_web_prices.py`**, page tests (pattern: `test_the_report_page_shows_sections_rows_and_listings`, which
changes with the page): the default page shows the largest section's label, one `prices-bar-row` per bar group plus
the head, and one `prices-post` per kept listing of that section with its listing URL; `?section=<other key>` shows
that section and marks its chip `is-selected`; `?section=nope` shows the default section with status 200; a listing
title with `<` and `"` is escaped; a tracker with no kept listing renders the heading and counts without a section.

Done when: `.venv/bin/pytest tests/test_web_prices.py tests/test_price_bars.py -q` passes; ruff clean;
`node --check src/carousearch/web/static/app.js` exits 0; `grep -rn "price-chart\|price_chart\|chart-dot" src tests`
prints nothing.

### Step 4: docs

`README.md` ("Price tracker"), `CLAUDE.md` (the `web/` row: `price_bars.py` in place of `price_chart.py`),
`docs/NEXT_STEPS.md` (section 4.10) and `docs/ROADMAP.md` (dated status history): replace what they say about the
chart with the bars page (chips, bars per year with a median tick, the posts list, this plan's file name), and note
in the dated history that the dot chart was built and removed the same day.

Done when: `grep -rn "PRICE_CHART_PLAN\|price_chart" README.md CLAUDE.md docs` prints nothing.

### Step 5: whole suite

`.venv/bin/pytest` once (1323 before this plan, 1 deselected) and `.venv/bin/ruff check src tests`. Put the new
count where the old one is in `docs/NEXT_STEPS.md` and `CLAUDE.md` (in the step 4 commit if it is not made yet,
otherwise a small commit of its own).

## 4. Not in this plan

Sorting or filtering the posts; a chart of any other kind; any change to `track`, the spec format or the stored data;
adding a tracker from the web page (planned next, its own plan file).
