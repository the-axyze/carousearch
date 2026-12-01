# Price chart plan

Written 2026-12-01 on `feature/price-tracker` (PR #8). Adds a chart to `/prices/{name}`: one dot per kept listing,
price against the tracker's date field, one small panel per section. Every dot links to its listing. The tables stay
below the chart as the table view. Nothing here reaches Carousell or a model.

> **Revision A (section 6) replaces the layout of sections 2 to 4.** The first version drew one small panel per
> section. Where the sections differ, section 6 wins.

## 1. What the owner asked for

"A nice chart to visualise it instead" of the tables, and "the links to the posts because I may actually want to take
a look at them and send them a message".

## 2. Design decisions (binding)

| Decision | Reason |
|---|---|
| Scatter, one dot per listing: x = the date group field by month, y = price | Most month rows hold 1 to 3 listings, so a range per month says little; dots show the trend and every listing |
| One panel per section (small multiples), every panel on the same two axes | The live tracker has 6 sections; a scatter can tell at most 3 colours apart reliably, so sections are split by panel, not by colour |
| One dot colour, a new `--chart-dot` token: `#2563eb` light, `#338ced` dark | Both pass the palette validator on the app's surfaces (`#ffffff`, `#18181b`); the dark accent `#6ea8fe` fails its lightness band |
| Listings without a month sit in a "no date" lane at the right edge | They stay visible and clickable (8 of 83 live) |
| Price axis starts at 0 | Simple and honest; costs little room |
| SVG drawn by the server (Jinja2), geometry from a pure function | No chart library, no build step; the geometry is unit-testable |
| Each dot is a real `<a href>` to the listing, new tab, with an SVG `<title>` | Works without JavaScript, by keyboard and by middle click |
| A small script adds one tooltip: price, month, title | Hover and focus show it; on a touch screen the first tap shows it with an Open link, so a tap never opens a listing blind |
| The chart appears only when a `group_by` field is a date field and at least one listing has a month | The code names no item: it knows only "date field" and "price" |

No item knowledge: no file in this plan may name a kind of item, a brand or a domain term. Tests use the neutral
fields already in `tests/test_price_ranges.py` (`variant` A/B, `expiry`).

## 3. Geometry (all in viewBox units; one panel is `0 0 320 200`)

Constants in `web/price_chart.py`:

```python
VIEW_WIDTH = 320
VIEW_HEIGHT = 200
PLOT_LEFT = 40      # room for the price labels
PLOT_RIGHT = 312    # right edge of the dated area when there is no "no date" lane
PLOT_TOP = 12
PLOT_BOTTOM = 172   # the baseline; year labels sit under it
NO_DATE_LANE_WIDTH = 52   # taken off the right of the dated area when any listing has no month
NO_DATE_LANE_INSET = 18   # the lane's centre, measured in from PLOT_RIGHT
MAX_PRICE_TICKS = 5
MAX_LABELLED_YEARS = 6    # more years than this: label every second one
```

- **Month index** of a key `YYYY-MM`: `year * 12 + month - 1`.
- **Dated area**: from `PLOT_LEFT` to `dated_right`, where `dated_right = PLOT_RIGHT` without a lane and
  `PLOT_RIGHT - NO_DATE_LANE_WIDTH` with one. The lane centre is `PLOT_RIGHT - NO_DATE_LANE_INSET`.
- **Time range**: `first_index` = January of the earliest listing year; `last_index` = January of the year after the
  latest listing year. So the range is never empty and every tick is a January.
  `x = PLOT_LEFT + (index - first_index) / (last_index - first_index) * (dated_right - PLOT_LEFT)`.
- **Year ticks**: one per January from `first_index` to `last_index` inclusive. Label is the year (`"2029"`), on every
  tick when there are at most `MAX_LABELLED_YEARS` + 1 ticks, otherwise on every second tick starting with the first;
  an unlabelled tick has label `""`.
- **Price range**: 0 to `price_axis_top`. `price_step(highest_price)` returns the smallest of 1, 2, 5 × 10^n whose
  multiples reach `highest_price` in at most `MAX_PRICE_TICKS` steps; `price_axis_top` is the first multiple of the
  step at or above `highest_price` (one step when the highest price is 0).
  `y = PLOT_BOTTOM - price / price_axis_top * (PLOT_BOTTOM - PLOT_TOP)`.
- **Price ticks**: 0, step, 2 × step … `price_axis_top`. Label by `price_tick_label`: `"0"`, `"500"`, `"5k"`, `"7.5k"`,
  `"10k"` (`f"{value / 1000:g}k"` from 1,000 up, `f"{value:g}"` below).
- Positions are rounded to 1 decimal place.

## 4. Steps

Do them in order. One commit per step. Run only the named test file while building.

### Step 1: chart geometry (pure)

**New file** `src/carousearch/web/price_chart.py`. Pattern to follow: `src/carousearch/web/price_view_models.py`
(module docstring that says it is pure, frozen dataclasses with a one-line comment each, small functions).
It imports `month_label`, `whole_dollars`, `ALL_ROW_LABEL`, `field_heading` from `price_view_models` and
`MONTH_KEY`, `months_until`, `PriceRangeReport` from `market.price_ranges`. `price_view_models` must not import
`price_chart`.

```python
@dataclass(frozen=True)
class ChartPoint:  # one listing
    x: float
    y: float
    url: str    # the listing's page
    title: str
    price: str  # "S$6,500"
    when: str   # "Jan 2031 · 49 mo", or "no date"


@dataclass(frozen=True)
class ChartTick:
    position: float  # x for a year tick, y for a price tick
    label: str       # "" for a tick without a label


@dataclass(frozen=True)
class ChartPanel:  # one section
    label: str
    count: int
    points: list[ChartPoint]


@dataclass(frozen=True)
class PlotArea:  # the fixed frame every panel shares, for the template
    width: int = VIEW_WIDTH
    height: int = VIEW_HEIGHT
    left: int = PLOT_LEFT
    right: int = PLOT_RIGHT
    top: int = PLOT_TOP
    bottom: int = PLOT_BOTTOM


@dataclass(frozen=True)
class PriceChart:
    heading: str                  # "Price by expiry"
    plot: PlotArea
    panels: list[ChartPanel]
    price_ticks: list[ChartTick]
    year_ticks: list[ChartTick]
    no_date_x: float | None       # the lane's centre; None when every listing has a month


def price_chart(report: PriceRangeReport) -> PriceChart | None:
    """The chart of a report: None when no group_by field is a date field or no listing has a month."""
```

Internal shape, so the two layouts share everything after the first function:

```python
@dataclass(frozen=True)
class DatedListing:
    month_key: str  # "YYYY-MM", or any other key for a listing without a month
    row: ListingRow


def panel_listings(report: PriceRangeReport) -> list[tuple[str, list[DatedListing]]] | None:
```

- The date field is the first name in `report.spec.group_by` whose `FieldSpec.type == "date"`. None: return None.
- Date field second in `group_by`: one entry per section, label `month_label(section.key)`, listings from
  `section.ranges` (`range.key` is the month key).
- Date field first (alone or followed by another field): one entry labelled `ALL_ROW_LABEL` holding every section's
  listings (`section.key` is the month key).
- `price_chart` returns None when no `DatedListing` in any panel has a key that matches `MONTH_KEY`.
- A key that does not match `MONTH_KEY` is a "no date" listing: `x = no_date_x`, `when = NO_DATE_LABEL` (`"no date"`).
- `when` for a month: `f"{month_label(key)} · {months_until(key, report.computed_at)} mo"`.
- `heading`: `f"Price by {field_heading(date_field_name)}"`.
- Points inside a panel keep the report's order (price ascending within a month).

Keep each function under about 15 lines: `panel_listings`, `time_range`, `year_ticks`, `price_step`, `price_ticks`,
`price_tick_label`, `chart_point`, `price_chart`.

**New file** `tests/test_price_chart.py`. Pattern: `tests/test_price_ranges.py` (reuse its `SPEC_VALUES` shape,
`make_row` and `tracked` helpers by importing them from that test module, as `tests/test_web_prices.py` does for its
own helpers; if a helper is not importable, copy the smallest version). Cover:

1. No date field in `group_by` gives None.
2. Every listing without a month gives None.
3. Two-field grouping: one panel per section, labels and counts right, one point per kept listing with its listing URL.
4. Date field first: one panel labelled `ALL_ROW_LABEL` with every listing.
5. x: a January listing of the earliest year sits at `PLOT_LEFT`; a later month sits further right; two listings of
   the same month share x.
6. y: price 0 would sit at `PLOT_BOTTOM`; the highest price sits at or below `PLOT_TOP` (y ≥ `PLOT_TOP`); a higher
   price has a smaller y.
7. A listing without a month: `x == chart.no_date_x`, `when == "no date"`; `no_date_x` is None when all have months,
   and the dated area then ends at `PLOT_RIGHT`.
8. Year ticks: Januaries from the earliest year to the year after the latest; all labelled up to 7 ticks, every
   second one beyond that.
9. `price_step` and `price_tick_label` as a table: 15,000 → step 5,000 → ticks 0, 5k, 10k, 15k; 9,888 → step 2,000 →
   top 10,000; 800 → step 200 → labels "200" …; 0 → one step.
10. `when` reads "Jan 2029 · 25 mo" for `NOW` of that test module.

Done when: `.venv/bin/pytest tests/test_price_chart.py -q` passes and `.venv/bin/ruff check src tests` is clean.

### Step 2: draw the chart on the page

**`src/carousearch/web/price_routes.py`**, `tracker_page`: add `"chart": price_chart(tracker.report)` to the context.
Nothing else in the route changes.

**New file** `src/carousearch/web/templates/partials/price_chart.html`, included from `price_tracker.html` between
the counts line and the sections loop, inside `{% if chart %}`. Pattern for a partial: `partials/error.html`.
The template reads the frame from `chart.plot` (step 1) and the route passes only `chart`.

Markup (one `<figure>` per panel):

```html
<section class="price-chart" aria-label="{{ chart.heading }}">
  <h3 class="price-chart-heading">{{ chart.heading }} <span class="muted">dot = listing</span></h3>
  <div class="price-chart-panels">
    {%- for panel in chart.panels %}
    <figure class="price-chart-panel">
      <figcaption>{{ panel.label }} <span class="muted">{{ panel.count }}</span></figcaption>
      <svg viewBox="0 0 {{ chart.plot.width }} {{ chart.plot.height }}" role="group" aria-label="{{ panel.label }}">
        {%- for tick in chart.price_ticks %}
        <line class="price-chart-grid" x1="{{ chart.plot.left }}" x2="{{ chart.plot.right }}" y1="{{ tick.position }}" y2="{{ tick.position }}"/>
        <text class="price-chart-tick" x="{{ chart.plot.left - 6 }}" y="{{ tick.position + 3 }}" text-anchor="end">{{ tick.label }}</text>
        {%- endfor %}
        {%- for tick in chart.year_ticks %}
        <line class="price-chart-axis" x1="{{ tick.position }}" x2="{{ tick.position }}" y1="{{ chart.plot.bottom }}" y2="{{ chart.plot.bottom + 4 }}"/>
        {%- if tick.label %}<text class="price-chart-tick" x="{{ tick.position }}" y="{{ chart.plot.bottom + 16 }}" text-anchor="middle">{{ tick.label }}</text>{% endif %}
        {%- endfor %}
        <line class="price-chart-axis" x1="{{ chart.plot.left }}" x2="{{ chart.plot.right }}" y1="{{ chart.plot.bottom }}" y2="{{ chart.plot.bottom }}"/>
        {%- if chart.no_date_x is not none %}
        <text class="price-chart-tick" x="{{ chart.no_date_x }}" y="{{ chart.plot.bottom + 16 }}" text-anchor="middle">no date</text>
        {%- endif %}
        {%- for point in panel.points %}
        <a class="price-chart-point" href="{{ point.url }}" target="_blank" rel="noopener noreferrer"
           data-price="{{ point.price }}" data-when="{{ point.when }}" data-title="{{ point.title }}">
          <title>{{ point.price }} · {{ point.when }} · {{ point.title }}</title>
          <circle class="price-chart-hit" cx="{{ point.x }}" cy="{{ point.y }}" r="12"/>
          <circle class="price-chart-dot" cx="{{ point.x }}" cy="{{ point.y }}" r="4.5"/>
        </a>
        {%- endfor %}
      </svg>
    </figure>
    {%- endfor %}
  </div>
</section>
```

The words "no date" appear once in the template (the lane's label) and once in Python (`NO_DATE_LABEL`, the
tooltip text).

**`src/carousearch/web/static/app.css`**: add `--chart-dot: #2563eb;` to the light `:root` block and
`--chart-dot: #338ced;` to the dark block (the same two places every other token is set). Add a
`/* --- price chart --- */` block after the prices block:

- `.price-chart { margin-bottom: 28px; }`, heading styled like `.prices-section-heading`.
- `.price-chart-panels { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px; position: relative; }`
- `.price-chart-panel { margin: 0; padding: 10px 10px 4px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); }`
- `figcaption`: 13.5px, weight 600. `svg { display: block; width: 100%; height: auto; overflow: visible; }`
- `.price-chart-grid { stroke: var(--border); stroke-width: 1; }`, `.price-chart-axis { stroke: var(--border-strong); stroke-width: 1; }`
- `.price-chart-tick { fill: var(--muted); font-size: 10px; font-variant-numeric: tabular-nums; }`
- `.price-chart-hit { fill: transparent; }`
- `.price-chart-dot { fill: var(--chart-dot); fill-opacity: 0.85; stroke: var(--surface); stroke-width: 2; }`
- `.price-chart-point:hover .price-chart-dot, .price-chart-point:focus-visible .price-chart-dot, .price-chart-point.is-active .price-chart-dot { fill-opacity: 1; stroke: var(--text); }`
- `.price-chart-point { outline: none; }` (the dot's stroke is the focus mark)

No new rule in the 640px block is needed: `auto-fill` gives one column on a phone.

**`tests/test_web_prices.py`**: extend. Pattern: `test_the_report_page_shows_sections_rows_and_listings`.

1. The tracker page has one `price-chart-panel` per section and one `price-chart-point` per kept listing, each with
   its listing URL as `href`.
2. A tracker whose `group_by` has no date field renders no `price-chart`.
3. A listing title with `<` and `"` in it is escaped in the `data-title` attribute and the `<title>` (Jinja
   autoescape; assert the raw string is absent).

Done when: `.venv/bin/pytest tests/test_web_prices.py tests/test_price_chart.py -q` passes; ruff clean.

### Step 3: tooltip script

**`src/carousearch/web/static/app.js`**: append one block inside the existing IIFE, after the last block, and add
"the price chart's tooltip" to the file's header comment. Pattern: the file's own document-level listeners with
`event.target.closest(...)`. Behaviour:

- One tooltip element per page, created on first use inside `.price-chart-panels` (which is `position: relative`):
  `<div class="price-chart-tip" role="status">` holding `<strong>` (price), a `<span>` (when), a `<span>` (title) and
  an `<a class="price-chart-open" target="_blank" rel="noopener noreferrer">Open</a>`. All text set with
  `textContent`; never `innerHTML`.
- `show(point)`: fill the four parts from `point.dataset` and `point.href.baseVal ?? point.getAttribute("href")`,
  mark the point `is-active` (and unmark the previous one), then place the tooltip above the dot: centred on the
  dot's `getBoundingClientRect()` relative to the container's rect, clamped so it stays inside the container, and
  below the dot when there is no room above.
- `hide()`: hide the tooltip, clear `is-active` and the pinned state.
- `pointerover` and `focusin` on a `.price-chart-point`: `show`. `pointerout` and `focusout`: `hide`, unless pinned.
- Touch: remember the last `pointerdown`'s `pointerType`. On `click` on a point, when that type is `"touch"` and the
  point is not the pinned one: `preventDefault()`, `show` it and pin it (class `is-pinned` on the tooltip, which
  makes the Open link visible and the tooltip clickable). A click on the pinned point, or on Open, follows the link.
  A `pointerdown` anywhere outside a point and outside the tooltip: `hide`.
- `Escape`: `hide`.

**`app.css`** (price chart block): `.price-chart-tip { position: absolute; z-index: 5; max-width: 240px; padding: 8px 10px; font-size: 12.5px; line-height: 1.35; background: var(--surface); border: 1px solid var(--border-strong); border-radius: 8px; box-shadow: var(--lift-shadow); pointer-events: none; }`,
`[hidden]` hides it, `strong` and the two spans are `display: block`, the title span clamps to 2 lines,
`.price-chart-open { display: none; }`, `.price-chart-tip.is-pinned { pointer-events: auto; }`,
`.price-chart-tip.is-pinned .price-chart-open { display: inline-block; margin-top: 4px; }`.

There is no JavaScript test runner in this repo and none is to be added. Done when: `node --check
src/carousearch/web/static/app.js` exits 0 and `.venv/bin/pytest tests/test_web_prices.py -q` still passes. The
reviewer checks the behaviour in a real browser.

### Step 4: docs

- `README.md`, "Price tracker" section: two sentences on the chart (what a dot is, that it links to the listing, the
  "no date" lane, that the tables stay below).
- `CLAUDE.md`, the `web/` row of the module table: add `price_chart.py` (pure chart geometry) beside
  `price_view_models.py`.
- `docs/NEXT_STEPS.md` section 4.10 and `docs/ROADMAP.md`'s dated status history: one dated line each (2026-12-01,
  chart added, this plan's file name). Update the test count line in NEXT_STEPS after step 5.

Done when: `grep -n "price_chart" README.md CLAUDE.md docs/NEXT_STEPS.md` shows the new lines.

### Step 5: whole suite

`.venv/bin/pytest` once (1300 before this plan, 1 deselected) and `.venv/bin/ruff check src tests`. Put the new test
count in `docs/NEXT_STEPS.md` (amend nothing: include it in the step 4 commit only if step 4 is not yet committed,
otherwise a small separate commit).

## 5. Not in this plan

A chart on the `/prices` list page; filters or zoom; a trend line; colours per section; any change to `track`, the
spec format or the stored data; messaging a seller from this page.

## 6. Revision A: one wide plot with section chips (2026-12-01, after the first browser check)

**What the browser check showed.** On the live tracker one section holds 54 of 83 listings, most of them inside two
years and S$2,000 of each other. In a 300px panel on shared axes those dots pile into a patch about 45px wide; the
other five panels are mostly empty; a phone has to scroll six panels. The tooltip also hid the neighbouring dots.

**What replaces it.** One plot the full width of the page with every listing in it, and a row of chips above it: "All"
and one per section. Picking a chip keeps that section's dots in colour and turns the others grey, so a section is
told apart by selection, never by hue (one colour plus grey). Every dot stays a link.

### 6.1 Geometry

x is a **percentage of the plot's width** (so the plot stretches from a phone to a desktop without scaling text or
dots); y is in **pixels** of a fixed height. The SVG has no `viewBox`.

```python
SVG_HEIGHT = 292
PLOT_TOP = 16        # the top gridline; its label sits above it
PLOT_BOTTOM = 264    # the baseline; year labels sit under it
DATED_LEFT = 8.0     # percent: left of it is room for the price labels
DATED_RIGHT = 98.0   # percent: right edge of the dated area without a "no date" lane
DATED_RIGHT_WITH_LANE = 82.0
NO_DATE_X = 94.0     # percent: the lane's centre
MAX_PRICE_TICKS = 5
MAX_LABELLED_YEARS = 6
```

- `x = DATED_LEFT + (index - first_index) / (last_index - first_index) * (dated_right - DATED_LEFT)`, rounded to 2
  decimal places. Time range, year ticks, price step, price ticks and their labels: unchanged from section 3.
- `y = PLOT_BOTTOM - price / price_axis_top * (PLOT_BOTTOM - PLOT_TOP)`, rounded to 1 decimal place.
- Remove `VIEW_WIDTH`, `VIEW_HEIGHT`, `PLOT_LEFT`, `PLOT_RIGHT`, `NO_DATE_LANE_WIDTH`, `NO_DATE_LANE_INSET`.

### 6.2 Data models (replace `ChartPanel`, `PlotArea`, `PriceChart`; extend `ChartPoint`)

```python
@dataclass(frozen=True)
class ChartPoint:  # one listing
    x: float       # percent of the plot's width
    y: float       # pixels from the top
    section: int   # index into PriceChart.sections
    url: str
    title: str
    price: str     # "S$6,500"
    detail: str    # "V · Jan 2031 · 49 mo", "V · no date"; without the "V · " part when there is one section


@dataclass(frozen=True)
class ChartSection:  # one chip
    label: str
    count: int


@dataclass(frozen=True)
class PlotArea:  # the fixed frame, for the template
    height: int = SVG_HEIGHT
    top: int = PLOT_TOP
    bottom: int = PLOT_BOTTOM


@dataclass(frozen=True)
class PriceChart:
    heading: str                  # "Price by expiry"
    plot: PlotArea
    sections: list[ChartSection]  # one per report section, or the single "all" section
    points: list[ChartPoint]      # section by section, each in the report's order
    price_ticks: list[ChartTick]
    year_ticks: list[ChartTick]
    no_date_x: float | None
```

`ChartPoint.when` is renamed `detail` and gains the section label in front (`f"{label} · {when}"`) when the chart has
more than one section. `panel_listings` keeps its job and return shape. `chart_panel` goes; `chart_point` takes the
section's index and label.

### 6.3 Steps

**Step 6: geometry.** `src/carousearch/web/price_chart.py` and `tests/test_price_chart.py` as 6.1 and 6.2. Update the
module docstring. Tests: adapt the existing ones (panels become `sections` plus `points` with a `section` index;
x bounds are `DATED_LEFT`, `DATED_RIGHT`, `DATED_RIGHT_WITH_LANE`, `NO_DATE_X`), and add: `detail` carries the section
label with two sections and not with one. Done when `.venv/bin/pytest tests/test_price_chart.py -q` passes.

**Step 7: page.** Replace `partials/price_chart.html` with:

```html
<section class="price-chart" aria-label="{{ chart.heading }}">
  <h3 class="price-chart-heading">{{ chart.heading }} <span class="muted">dot = listing</span></h3>
  {%- if chart.sections|length > 1 %}
  <div class="price-chart-chips" role="radiogroup" aria-label="Show">
    <label class="price-chart-chip"><input type="radio" name="chart-section" value="" checked> All</label>
    {%- for section in chart.sections %}
    <label class="price-chart-chip"><input type="radio" name="chart-section" value="{{ loop.index0 }}"> {{ section.label }} <span class="muted">{{ section.count }}</span></label>
    {%- endfor %}
  </div>
  {%- endif %}
  <div class="price-chart-frame">
    <svg class="price-chart-plot" width="100%" height="{{ chart.plot.height }}" role="group" aria-label="{{ chart.heading }}">
      {%- for tick in chart.price_ticks %}
      <line class="price-chart-grid" x1="0" x2="100%" y1="{{ tick.position }}" y2="{{ tick.position }}"/>
      <text class="price-chart-tick" x="0" y="{{ tick.position - 4 }}">{{ tick.label }}</text>
      {%- endfor %}
      {%- for tick in chart.year_ticks %}
      <line class="price-chart-axis" x1="{{ tick.position }}%" x2="{{ tick.position }}%" y1="{{ chart.plot.bottom }}" y2="{{ chart.plot.bottom + 4 }}"/>
      {%- if tick.label %}<text class="price-chart-tick" x="{{ tick.position }}%" y="{{ chart.plot.bottom + 18 }}" text-anchor="middle">{{ tick.label }}</text>{% endif %}
      {%- endfor %}
      <line class="price-chart-axis" x1="0" x2="100%" y1="{{ chart.plot.bottom }}" y2="{{ chart.plot.bottom }}"/>
      {%- if chart.no_date_x is not none %}
      <text class="price-chart-tick" x="{{ chart.no_date_x }}%" y="{{ chart.plot.bottom + 18 }}" text-anchor="middle">no date</text>
      {%- endif %}
      {%- for point in chart.points %}
      <a class="price-chart-point" href="{{ point.url }}" target="_blank" rel="noopener noreferrer"
         aria-label="{{ point.price }} · {{ point.detail }} · {{ point.title }}"
         data-section="{{ point.section }}" data-price="{{ point.price }}" data-detail="{{ point.detail }}" data-title="{{ point.title }}">
        <circle class="price-chart-hit" cx="{{ point.x }}%" cy="{{ point.y }}" r="12"/>
        <circle class="price-chart-dot" cx="{{ point.x }}%" cy="{{ point.y }}" r="4.5"/>
      </a>
      {%- endfor %}
    </svg>
  </div>
</section>
```

Notes on that markup: the SVG `<title>` is gone on purpose (the browser would show its own tooltip on top of ours);
`aria-label` carries the same words. The 0 price tick has no label problem: its label sits just above the baseline.

`app.css`, price chart block: drop `.price-chart-panels`, `.price-chart-panel` and their `figcaption`/`svg` rules. Add:

- `.price-chart-frame { position: relative; padding: 10px 12px 4px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); }`
- `.price-chart-plot { display: block; overflow: visible; }`
- `.price-chart-tick` gets `font-size: 11px`.
- `.price-chart-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }`
- `.price-chart-chip { padding: 4px 10px; font-size: 13px; border: 1px solid var(--border-strong); border-radius: 999px; cursor: pointer; }`,
  `.price-chart-chip input { position: absolute; opacity: 0; pointer-events: none; }`,
  `.price-chart-chip:has(input:checked) { background: var(--accent-soft); border-color: var(--accent-border); }`,
  `.price-chart-chip:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 1px; }`
- `.price-chart-point.is-muted .price-chart-dot { fill: var(--faint); fill-opacity: 0.4; }`

`tests/test_web_prices.py`: adapt the chart tests: one `price-chart-chip` per section plus "All"; one
`price-chart-point` per kept listing with its `href` and its `data-section`; no chips when the chart has one
section (date field first in `group_by`); the escaping test now covers `data-title` and `aria-label`.
Done when `.venv/bin/pytest tests/test_web_prices.py tests/test_price_chart.py -q` passes.

**Step 8: script.** `app.js`, the price chart block:

- The tooltip is created inside `.price-chart-frame` (was `.price-chart-panels`); its second line reads
  `point.dataset.detail`.
- While a dot is pinned, hover and focus on another dot do nothing (`pointerover`/`focusin` return early when
  `pinnedPoint` is set); a tap on another dot re-pins as before.
- Chips: on `change` of an input named `chart-section`, for every `.price-chart-point` of that chart toggle
  `is-muted` (`value !== "" && point.dataset.section !== value`), then `append` the points that are not muted to
  their parent again, in their current order, so they are drawn and hit on top of the grey ones. Also `hideChartTip()`.

Done when `node --check src/carousearch/web/static/app.js` exits 0.

**Step 9: docs and suite.** README, CLAUDE.md, NEXT_STEPS and ROADMAP lines from step 4: reword to one wide plot
with section chips. Then `.venv/bin/pytest` once and `ruff check src tests`; put the new count where the old one is.

One commit per step 6 to 9, same message rules. Do not rewrite or amend the earlier commits.
