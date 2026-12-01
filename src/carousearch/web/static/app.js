// Requests, debouncing and swaps are HTMX attributes in the templates. This file adds the "/", Esc and Ctrl+Enter
// keys, the Filters | Ask switch's address, Ask's method templates, Ask's refusal messages, the Details toggle and
// Close button, the form state that HTMX's history snapshots need, outreach's Send button count, and the price
// chart's tooltip and section chips.
(() => {
  const askMode = () => document.getElementById("mode-ask")?.checked;
  document.addEventListener("keydown", (event) => {
    const inField = event.target.closest("input, select, textarea");
    if (event.key === "/" && !inField) {
      event.preventDefault();
      document.getElementById(askMode() ? "prompt" : "query").focus();
    } else if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && event.target.id === "prompt") {
      event.preventDefault();
      if (!document.getElementById("ask-run-button").disabled) document.getElementById("ask-form").requestSubmit();
    } else if (event.key === "Escape" && inField) event.target.blur();
  });

  // The switch only shows one section or the other (CSS). The address follows it, so a reload keeps the mode;
  // the Filters address (with its search) comes back when switching back.
  let filtersAddress = askMode() ? "/" : location.pathname + location.search;
  document.addEventListener("change", (event) => {
    if (event.target.name !== "mode" || !event.target.closest(".mode-switch")) return;
    for (const radio of document.querySelectorAll(".mode-switch input")) radio.toggleAttribute("checked", radio.checked);
    if (askMode()) filtersAddress = location.pathname + location.search;
    history.replaceState(history.state, "", askMode() ? "/?mode=ask" : filtersAddress);
    document.getElementById(askMode() ? "prompt" : "query").focus();
  });

  // A method template puts its example request, with <placeholders> to replace, in the prompt box; nothing runs.
  document.addEventListener("click", (event) => {
    const template = event.target.closest("[data-prefill]");
    if (!template) return;
    const prompt = document.getElementById("prompt");
    prompt.value = template.dataset.prefill;
    prompt.focus();
    const placeholder = prompt.value.indexOf("<");
    if (placeholder >= 0) prompt.setSelectionRange(placeholder, prompt.value.indexOf(">", placeholder) + 1);
  });

  // Ask's refusals (no key, empty prompt, a run in progress, an unknown run) come with a 4xx status, which HTMX
  // does not swap by default; in the Ask section, show them.
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.elt.closest(".ask-mode") && [403, 404, 409, 422].includes(event.detail.xhr.status)) {
      event.detail.shouldSwap = true;
      event.detail.isError = false;
      // A refused send keeps the drafts on the page and shows its reason above the Send button.
      if (event.detail.elt.id === "outreach-review") {
        event.detail.target = document.getElementById("outreach-review-error");
        event.detail.swapOverride = "innerHTML";
      }
    }
  });
  // Outreach: the Send button says how many drafts are ticked, and is off when none are.
  document.addEventListener("change", (event) => {
    if (!event.target.matches("[data-outreach-check]")) return;
    const form = event.target.closest("form");
    const count = form.querySelectorAll("[data-outreach-check]:checked").length;
    const button = form.querySelector("[data-outreach-send]");
    button.textContent = `Send ${count} message${count === 1 ? "" : "s"}`;
    button.disabled = count === 0;
  });
  const closeDetail = (button) => {
    button.setAttribute("aria-expanded", "false");
    document.getElementById(button.getAttribute("aria-controls")).replaceChildren();
  };
  // A Details button whose panel is open closes it instead of loading the listing again.
  document.addEventListener("htmx:beforeRequest", (event) => {
    if (event.detail.elt.matches("[data-detail-toggle][aria-expanded='true']")) {
      event.preventDefault();
      closeDetail(event.detail.elt);
    }
  });
  document.addEventListener("click", (event) => {
    const panel = event.target.closest("[data-detail-close]")?.closest(".detail");
    if (panel) closeDetail(document.querySelector(`[aria-controls="${panel.id}"]`));
  });

  // HTMX saves the page's HTML before each search, and live form values are not in the HTML. Writing them in
  // once results arrive makes Back and Forward show the filters that produced each page of results.
  document.addEventListener("htmx:afterSwap", (event) => {
    const trigger = event.detail.requestConfig?.elt;
    if (trigger?.matches("[data-detail-toggle]")) trigger.setAttribute("aria-expanded", "true");
    if (event.detail.target?.id !== "results") return;
    for (const field of document.querySelectorAll("#search-form input")) {
      if (field.type === "checkbox") field.toggleAttribute("checked", field.checked);
      else field.setAttribute("value", field.value);
    }
    for (const option of document.querySelectorAll("#search-form option")) option.toggleAttribute("selected", option.selected);
  });

  // The price chart's tooltip: the price, month and title of the dot under the pointer or in focus. On a touch screen
  // the first tap on a dot pins the tooltip with an Open link instead of following the dot's link, so a tap never
  // opens a listing blind; a second tap on the same dot, or Open, follows it.
  let chartTip = null;
  let activePoint = null;
  let pinnedPoint = null;
  let lastPointerType = "";
  const createChartTip = (container) => {
    const tip = document.createElement("div");
    tip.className = "price-chart-tip";
    tip.setAttribute("role", "status");
    tip.hidden = true;
    const open = document.createElement("a");
    open.className = "price-chart-open";
    open.target = "_blank";
    open.rel = "noopener noreferrer";
    open.textContent = "Open";
    tip.append(document.createElement("strong"), document.createElement("span"), document.createElement("span"), open);
    container.append(tip);
    return tip;
  };
  // Above the dot and centred on it, kept inside the chart's frame; below the dot when there is no room above.
  const placeChartTip = (point, container) => {
    const dot = point.querySelector(".price-chart-dot").getBoundingClientRect();
    const box = container.getBoundingClientRect();
    const left = dot.left + dot.width / 2 - box.left - chartTip.offsetWidth / 2;
    const above = dot.top - box.top - chartTip.offsetHeight - 8;
    chartTip.style.left = `${Math.max(0, Math.min(left, box.width - chartTip.offsetWidth))}px`;
    chartTip.style.top = `${above >= 0 ? above : dot.bottom - box.top + 8}px`;
  };
  const showChartTip = (point) => {
    const container = point.closest(".price-chart-frame");
    chartTip ??= createChartTip(container);
    const [price, detail, title, open] = chartTip.children;
    price.textContent = point.dataset.price;
    detail.textContent = point.dataset.detail;
    title.textContent = point.dataset.title;
    open.href = point.href.baseVal ?? point.getAttribute("href");
    activePoint?.classList.remove("is-active");
    point.classList.add("is-active");
    activePoint = point;
    chartTip.hidden = false;
    placeChartTip(point, container);
  };
  const hideChartTip = () => {
    if (!chartTip) return;
    chartTip.hidden = true;
    chartTip.classList.remove("is-pinned");
    activePoint?.classList.remove("is-active");
    activePoint = null;
    pinnedPoint = null;
  };
  // While a dot is pinned, hover and focus leave the tooltip on it; a tap on another dot pins that one instead.
  for (const type of ["pointerover", "focusin"]) {
    document.addEventListener(type, (event) => {
      if (pinnedPoint) return;
      const point = event.target.closest(".price-chart-point");
      if (point) showChartTip(point);
    });
  }
  for (const type of ["pointerout", "focusout"]) {
    document.addEventListener(type, (event) => {
      if (event.target.closest(".price-chart-point") && !pinnedPoint) hideChartTip();
    });
  }
  document.addEventListener("pointerdown", (event) => {
    lastPointerType = event.pointerType;
    if (!event.target.closest(".price-chart-point, .price-chart-tip")) hideChartTip();
  });
  document.addEventListener("click", (event) => {
    const point = event.target.closest(".price-chart-point");
    if (!point || lastPointerType !== "touch" || point === pinnedPoint) return;
    event.preventDefault();
    showChartTip(point);
    pinnedPoint = point;
    chartTip.classList.add("is-pinned");
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideChartTip();
  });
  // A section chip keeps that section's dots in colour and greys the others ("All" greys none). The coloured dots
  // are moved to the end of the plot, in their order, so they are drawn and hit on top of the grey ones.
  document.addEventListener("change", (event) => {
    if (event.target.name !== "chart-section") return;
    const section = event.target.value;
    const points = event.target.closest(".price-chart").querySelectorAll(".price-chart-point");
    for (const point of points) point.classList.toggle("is-muted", section !== "" && point.dataset.section !== section);
    for (const point of points) {
      if (!point.classList.contains("is-muted")) point.parentElement.append(point);
    }
    hideChartTip();
  });
})();
