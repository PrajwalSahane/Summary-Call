import { escape as e, n, short, usd, seconds, title, query } from "./format.js";
const views = {
  overview: [
    "Overview",
    "PROCESSING INTELLIGENCE",
    "Your documents, model usage and costs in one clear view.",
  ],
  documents: [
    "Documents",
    "FOLLOW THE EVIDENCE",
    "Trace a PDF from its processing outcome to the calls it consumed.",
  ],
  usage: [
    "AI usage",
    "TOKENS & MODELS",
    "Input, visible output and thinking — counted separately.",
  ],
  resources: [
    "PDF resources",
    "DIGITAL VS SCANNED",
    "Compare measured consumption per processed PDF and per page.",
  ],
  customers: [
    "Customers",
    "CONSUMPTION BY CUSTOMER",
    "See which firms and client companies consume processing resources.",
  ],
  formats: [
    "Format library",
    "LEARNING & REUSE",
    "Reusable configurations observed in your processing records.",
  ],
  runtime: [
    "Runtime",
    "CONFIGURATION & COVERAGE",
    "Separate recorded configuration from current runtime assumptions.",
  ],
};
const keys = [
  "customer",
  "company",
  "start",
  "end",
  "input_type",
  "status",
  "model",
  "search",
];
const initial = new URLSearchParams(location.search);
const state = {
  view: views[location.hash.slice(1)] ? location.hash.slice(1) : "overview",
  filters: Object.fromEntries(keys.map((k) => [k, initial.get(k) || ""])),
  key: "",
  mode: "unknown",
  analytics: null,
  documents: { items: [], total: 0 },
  options: null,
  formats: null,
  runtime: null,
  offset: 0,
  controller: null,
  sequence: 0,
};
const $ = (s) => document.querySelector(s),
  content = $("#content"),
  dialog = $("#document-dialog");
const status = (v) => `<span class="status ${e(v)}">${e(title(v))}</span>`;
const tag = (v) => `<span class="type-tag">${e(title(v))}</span>`;
const stat = (a, b, c) =>
  `<div class="stat"><span class="stat-label">${e(a)}</span><strong class="stat-value">${e(b)}</strong><span class="stat-note">${e(c)}</span></div>`;
const panel = (h, s, b, action = "") =>
  `<section class="panel pad"><div class="panel-head"><div><h2>${e(h)}</h2><p>${e(s)}</p></div>${action}</div>${b}</section>`;
const definitions = (rows) =>
  `<dl>${rows.map(([a, b]) => `<div class="definition"><dt>${e(a)}</dt><dd>${e(b ?? "Not recorded")}</dd></div>`).join("")}</dl>`;
const empty = (
  h = "No activity in this selection",
  t = "Change the filters, or process a statement in the accounting app.",
) => `<div class="empty"><h2>${e(h)}</h2><p>${e(t)}</p></div>`;
const table = (heads, rows) =>
  `<div class="table-wrap"><table><thead><tr>${heads.map((h) => `<th>${e(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
async function api(path, { signal, raw = false } = {}) {
  const response = await fetch("/api/" + path, {
    signal,
    headers: state.key ? { Authorization: "Bearer " + state.key } : {},
  });
  if (response.status === 401) {
    $("#login").hidden = false;
    $("#authenticated").hidden = true;
    throw Object.assign(
      new Error("Enter the internal dashboard read key to continue."),
      { status: 401 },
    );
  }
  if (!response.ok) {
    let message = "The dashboard request failed.";
    try {
      const data = await response.json();
      if (typeof data.detail === "string") message = data.detail;
    } catch {}
    throw Object.assign(new Error(message), { status: response.status });
  }
  return raw ? response : response.json();
}
function syncURL() {
  const params = query(state.filters);
  history.replaceState(
    null,
    "",
    location.pathname + (params ? "?" + params : "") + "#" + state.view,
  );
}
function navigation() {
  $("#navigation").innerHTML = Object.entries(views)
    .map(
      ([id, [label]], i) =>
        `<a class="nav-link" href="#${id}" ${state.view === id ? 'aria-current="page"' : ""}><span class="nav-number">0${i + 1}</span>${e(label)}</a>`,
    )
    .join("");
  const [label, eyebrow, description] = views[state.view];
  $("#breadcrumb").textContent = label;
  $("#page-title").textContent = label;
  $("#eyebrow").textContent = eyebrow;
  $("#page-description").textContent = description;
}
function filterControls() {
  for (const k of ["start", "end", "input_type"])
    $("#filters").elements[k].value = state.filters[k];
  if (!state.options) return;
  $("#customer").innerHTML =
    '<option value="">All firms</option>' +
    state.options.customers
      .map((x) => `<option value="${e(x.id)}">${e(x.name)}</option>`)
      .join("");
  $("#customer").value = state.filters.customer;
  $("#company").innerHTML =
    '<option value="">All companies</option>' +
    state.options.companies
      .filter(
        (x) => !state.filters.customer || x.firm_id === state.filters.customer,
      )
      .map((x) => `<option value="${e(x.id)}">${e(x.name)}</option>`)
      .join("");
  $("#company").value = state.filters.company;
}
function tokenStrip(s) {
  return `<div class="token-strip">${["input", "output", "thinking"]
    .map((key, i) => {
      const f = s.tokens[key + "_tokens"];
      return `<div class="token-item"><div class="token-label"><span class="swatch ${key}"></span>${["Input tokens", "Visible output tokens", "Thinking tokens"][i]}</div><strong class="token-value">${n(f.known)}</strong><span class="token-note">Complete in ${f.complete_runs}/${s.runs} runs · known total</span></div>`;
    })
    .join("")}</div>`;
}
function overviewStats(s) {
  return `<div class="stats">${stat("Distinct PDFs", n(s.documents), `${n(s.runs)} processing runs · ${n(s.pages)} known run pages`)}${stat("Known provider cost", usd(s.known_cost_usd), `${s.cost_complete_runs}/${s.runs} runs fully priced`)}${stat("Provider requests", n(s.requests), `${s.requests_complete_runs}/${s.runs} runs with complete call counts`)}${stat("p95 processing time", seconds(s.p95_seconds), "All timed runs, including failures")}</div>`;
}
function trendChart(daily) {
  if (!daily.length) return empty();
  const max = Math.max(...daily.map((d) => d.total_known_tokens), 1);
  return `<div class="legend"><span><i class="swatch"></i>Input</span><span><i class="swatch output"></i>Visible output</span><span><i class="swatch thinking"></i>Thinking</span></div><div class="chart" role="group" aria-label="Daily known tokens; select a day to filter"><div class="chart-axis"><span>${short(max)}</span><span>${short(max / 2)}</span><span>0</span></div><div class="chart-plot">${daily.map((d) => `<button class="chart-bar" data-day="${e(d.date)}" style="height:${Math.max((d.total_known_tokens / max) * 100, 1)}%" title="${e(d.date)} · input ${n(d.tokens.input_tokens.known)}, output ${n(d.tokens.output_tokens.known)}, thinking ${n(d.tokens.thinking_tokens.known)}" aria-label="Filter ${e(d.date)}: ${n(d.total_known_tokens)} known tokens">${["input", "output", "thinking"].map((f) => `<span class="chart-segment ${f}" style="height:${d.total_known_tokens ? (d.tokens[f + "_tokens"].known / d.total_known_tokens) * 100 : 0}%"></span>`).join("")}</button>`).join("")}</div></div><div class="chart-dates"><span>${e(daily[0].date)}</span><span>${e(daily.at(-1).date)}</span></div><div class="chart-note">Known tokens by run admission date · select a day to investigate</div>`;
}
function mixChart(s) {
  const kinds = ["digital", "scanned", "mixed", "unknown"],
    colors = [
      "var(--input)",
      "var(--output)",
      "var(--thinking)",
      "var(--muted)",
    ];
  let last = 0;
  const stops = kinds.map((k, i) => {
    const next = last + (s.input_types[k].runs / (s.runs || 1)) * 100;
    const stop = `${colors[i]} ${last}% ${next}%`;
    last = next;
    return stop;
  });
  return `<div class="mix"><div class="donut" style="background:conic-gradient(${stops.join(",")})" role="img" aria-label="PDF types by processing run"><div class="donut-hole"><strong>${n(s.runs)}</strong><span>runs</span></div></div><div class="mix-legend">${kinds.map((k, i) => `<button class="mix-row" data-kind="${k}"><span><i class="swatch" style="background:${colors[i]}"></i>${title(k)}</span><strong>${n(s.input_types[k].runs)}</strong></button>`).join("")}</div></div><div class="panel-foot">${n(s.input_types.digital.documents)} digital PDFs · ${n(s.input_types.scanned.documents)} scanned PDFs · ${n(s.input_types.mixed.documents)} mixed PDFs</div>`;
}
function documentTable(docs) {
  if (!docs.items.length) return empty();
  return table(
    [
      "PDF / client company",
      "Input type",
      "Route",
      "Input / output / thinking",
      "Known cost",
      "Outcome",
    ],
    docs.items.map((r) => {
      const t = r.totals,
        known = ["input", "output", "thinking"].every(
          (k) => t[k + "_tokens_complete"],
        );
      return `<tr><td><button class="text-link" data-run="${e(r.id)}">${e(r.filename)}</button><small>${e(r.company)} · ${n(r.pages)} pages</small></td><td>${tag(r.input_type)}</td><td>${e(title(r.route))}<small>${r.recipe ? e(title(r.recipe.status)) : "No format recorded"}</small></td><td class="num">${n(t.input_tokens)} / ${n(t.output_tokens)} / ${n(t.thinking_tokens)}<small>${known ? "Complete" : "Partial or unrecorded"} · ${t.requests_complete ? "" : "≥ "}${n(t.requests)} calls</small></td><td class="num">${usd(t.cost_usd)}<small>${t.cost_usd_complete ? "Complete" : "Partial / unknown"}</small></td><td>${status(r.status)}<small>${seconds(r.duration_seconds)}</small></td></tr>`;
    }),
  );
}
function scanTokenAverage(r) {
  const keys = ["input_tokens", "output_tokens", "thinking_tokens"];
  return keys.every(
    (k) =>
      r.averages[k].samples === r.processed_runs &&
      r.averages[k].average !== null,
  )
    ? n(keys.reduce((sum, k) => sum + r.averages[k].average, 0))
    : "See measured categories";
}
function overview() {
  const { summary: s, daily, resources } = state.analytics,
    scan = resources.find((r) => r.input_type === "scanned"),
    digital = resources.find((r) => r.input_type === "digital");
  return (
    overviewStats(s) +
    tokenStrip(s) +
    `<div class="grid">${panel("Token consumption over time", "Input, output and thinking across selected processing runs", trendChart(daily))}${panel("Digital or scanned?", "Input classification is separate from extraction route", mixChart(s))}</div><div class="grid equal">${panel(
      "Scanned PDF consumption",
      "Averages for complete and reviewable scans only",
      definitions([
        ["Processed scans", `${scan.processed_runs} of ${scan.runs} runs`],
        ["Average tokens / scanned PDF", scanTokenAverage(scan)],
        ["Average cost / scanned PDF", usd(scan.averages.cost_usd.average)],
        [
          "Average scan processing time",
          seconds(scan.averages.duration_seconds.average),
        ],
        [
          "Average digital processing time",
          seconds(digital.averages.duration_seconds.average),
        ],
      ]),
      '<a class="text-link" href="#resources">Compare resources →</a>',
    )}${panel("Needs attention", "Technical completion, review and posting are separate", `<div class="health-row"><span>Review needed<small>Source or verification checks need a person</small></span><button class="text-link" data-status="review">${n(s.status.review)} →</button></div><div class="health-row"><span>Failed / blocked<small>Inspect errors and extraction policy</small></span><strong>${n(s.status.failed + s.status.blocked)}</strong></div><div class="health-row"><span>Unknown provider cost<small>These records are not treated as free</small></span><strong>${n(s.unknown_cost_records)}</strong></div><div class="health-row"><span>Incomplete telemetry<small>Historical stages may not have been recorded</small></span><strong>${n(s.runs - s.telemetry_complete_runs)}</strong></div>`)}</div><div class="grid equal">${panel("Extraction paths", "Recorded decisions for the selected runs", definitions(Object.entries(s.routes).map(([key, value]) => [title(key), n(value)])))}${panel("Database persistence", "Processing and saving are separate outcomes", definitions(Object.entries(s.persistence).map(([key, value]) => [title(key), n(value)])))}</div><section class="panel"><div class="table-heading"><div><h2>Recent document runs</h2><p class="tiny">Trace every total to its evidence</p></div><a class="text-link" href="#documents">View all documents →</a></div>${documentTable({ items: state.documents.items.slice(0, 5) })}</section>`
  );
}
function documents() {
  return `<div class="toolbar"><input id="search" placeholder="Search PDF, company or run ID" aria-label="Search documents" value="${e(state.filters.search)}"><select id="status-filter" aria-label="Processing status"><option value="">All outcomes</option>${["processing", "complete", "review", "failed", "blocked", "cancelled"].map((s) => `<option value="${s}" ${state.filters.status === s ? "selected" : ""}>${title(s)}</option>`).join("")}</select><select id="model-filter" aria-label="Model"><option value="">All models</option>${state.options.models.map((m) => `<option value="${e(m)}" ${state.filters.model === m ? "selected" : ""}>${e(m)}</option>`).join("")}</select><button id="search-button" class="secondary">Search</button></div><section class="panel">${documentTable(state.documents)}<div class="pagination"><span>${state.documents.total ? `${state.offset + 1}–${Math.min(state.offset + 30, state.documents.total)}` : "0"} of ${n(state.documents.total)} runs</span><div><button class="secondary" data-page="prev" ${state.offset === 0 ? "disabled" : ""}>Previous</button><button class="secondary" data-page="next" ${state.offset + 30 >= state.documents.total ? "disabled" : ""}>Next</button></div></div></section>`;
}
function stageBars(stages) {
  const max = Math.max(
    ...stages.map((s) => Number(s.known_cost_usd)),
    0.000001,
  );
  return `<div class="stage-chart">${stages.map((s) => `<div class="bar-row"><span>${e(title(s.stage))}</span><div class="bar-track"><div class="bar-fill" style="width:${(Number(s.known_cost_usd) / max) * 100}%"></div></div><span class="bar-value">${usd(s.known_cost_usd)}</span></div>`).join("")}</div>`;
}
function usage() {
  const a = state.analytics;
  return (
    tokenStrip(a.summary) +
    `<div class="grid">${panel("Known usage by day", "Thinking is separate from visible output", trendChart(a.daily))}${panel("Where the cost goes", "Known cost by stage · USD", stageBars(a.stages))}</div><section class="panel"><div class="table-heading"><h2>Provider and model analytics</h2><span class="tiny">Requested model · recorded duration may cover an aggregated stage</span></div>${table(
      [
        "Model / provider",
        "Requests",
        "Input tokens",
        "Output tokens",
        "Thinking tokens",
        "Known cost",
        "Failed / unknown",
        "p95 record",
      ],
      a.models.map(
        (m) =>
          `<tr><td><button class="text-link" data-model="${e(m.model)}">${e(m.model)}</button><small>${e(m.provider)} · ${m.unknown_token_records} incomplete token records</small></td><td class="num">${n(m.requests)}</td><td class="num">${n(m.input_tokens)}</td><td class="num">${n(m.output_tokens)}</td><td class="num">${n(m.thinking_tokens)}</td><td class="num">${usd(m.known_cost_usd)}<small>${m.unknown_cost_records} unknown cost records</small></td><td class="num">${n(m.failed_records)}</td><td class="num">${seconds(m.p95_seconds)}</td></tr>`,
      ),
    )}</section><div class="notice" style="margin-top:20px">Totals show known usage. Thinking is excluded from visible output here; cached input is already part of input. OCR may incur charges without language-model tokens.</div>`
  );
}
function resources() {
  const rows = state.analytics.resources,
    metrics = [
      ["input_tokens", "Input tokens", (v) => n(v, 1)],
      ["output_tokens", "Visible output tokens", (v) => n(v, 1)],
      ["thinking_tokens", "Thinking tokens", (v) => n(v, 1)],
      ["requests", "Provider requests", (v) => n(v, 1)],
      ["cost_usd", "Cost · USD", usd],
      ["duration_seconds", "Wall time", seconds],
      ["cpu_seconds", "Local worker CPU", seconds],
      ["peak_memory_mb", "Worker peak memory · MB", (v) => n(v, 1)],
      ["ocr_pages", "OCR pages", (v) => n(v, 1)],
      [
        "source_bytes",
        "Source size · MB",
        (v) => (v == null ? "Not recorded" : n(v / 1e6, 2)),
      ],
    ];
  return `<div class="resource-grid">${rows
    .filter((r) => r.input_type !== "unknown")
    .map(
      (r) =>
        `<section class="resource-card ${r.input_type === "scanned" ? "featured" : ""}"><h2>${title(r.input_type)} PDFs</h2><small>${r.processed_runs} processed · ${r.blocked_runs} blocked · ${r.runs} total runs</small><div class="resource-label">Average processing time</div><strong>${seconds(r.averages.duration_seconds.average)}</strong><small>${r.averages.duration_seconds.samples}/${r.processed_runs} measured · p95 ${seconds(r.p95_seconds)}</small><div class="resource-sub"><div><b>${usd(r.averages.cost_usd.average)}</b><span>avg cost / processed PDF</span></div><div><b>${n(r.averages.ocr_pages.average, 1)}</b><span>avg OCR pages</span></div></div></section>`,
    )
    .join(
      "",
    )}</div><div class="notice"><strong>Fair comparisons:</strong> averages use complete or reviewable processing runs. Each cell shows measured / eligible samples. Failed, blocked and cancelled runs remain in counts and total spend, but are excluded from these successful-processing averages.</div><section class="panel"><div class="table-heading"><div><h2>Average consumption per processed PDF</h2><p class="tiny">CPU and memory require isolated-worker measurements. Provider GPU use is not exposed.</p></div></div>${table(
    ["Resource", ...rows.map((r) => title(r.input_type) + " PDFs")],
    metrics.map(
      ([key, label, format]) =>
        `<tr><td>${e(label)}</td>${rows
          .map((r) => {
            const m = r.averages[key];
            return `<td class="num">${format(m.average)}<small>${m.samples}/${m.eligible} measured</small></td>`;
          })
          .join("")}</tr>`,
    ),
  )}</section><section class="panel" style="margin-top:20px"><div class="table-heading"><div><h2>Consumption per page</h2><p class="tiny">Weighted: measured resource total ÷ pages from those same measured runs</p></div></div>${table(
    ["Resource", ...rows.map((r) => title(r.input_type))],
    metrics
      .filter(([key]) => key !== "peak_memory_mb")
      .map(
        ([key, label, format]) =>
          `<tr><td>${e(label)} / page</td>${rows.map((r) => `<td class="num">${format(r.averages[key].per_page)}<small>${n(r.averages[key].measured_pages)} measured pages</small></td>`).join("")}</tr>`,
      ),
  )}</section>`;
}
function customers() {
  return `<section class="panel"><div class="table-heading"><h2>Consumption by billing firm</h2><span class="tiny">Select a customer to investigate</span></div>${table(
    [
      "Customer",
      "PDFs / runs",
      "Digital / scanned / mixed runs",
      "Input",
      "Output",
      "Thinking",
      "Known cost",
      "Attention",
    ],
    state.analytics.customers.map(
      (c) =>
        `<tr><td><button class="text-link" data-customer="${e(c.id)}">${e(c.name)}</button></td><td class="num">${n(c.documents)} / ${n(c.runs)}</td><td class="num">${c.input_types.digital.runs} / ${c.input_types.scanned.runs} / ${c.input_types.mixed.runs}</td><td class="num">${short(c.tokens.input_tokens.known)}</td><td class="num">${short(c.tokens.output_tokens.known)}</td><td class="num">${short(c.tokens.thinking_tokens.known)}</td><td class="num">${usd(c.known_cost_usd)}<small>${c.cost_complete_runs}/${c.runs} priced</small></td><td class="num">${c.status.review + c.status.failed + c.status.blocked}</td></tr>`,
    ),
  )}</section><div class="grid equal" style="margin-top:20px">${panel(
    "One attribution chain",
    "Consistent identifiers across every view",
    definitions([
      ["Customer", "Accounting billing firm"],
      ["Company", "Client company under that firm"],
      ["PDF", "Scoped source identity"],
      ["Run", "One processing execution"],
      ["AI attempt", "One dispatch, where recorded"],
    ]),
  )}${panel("Usage is separate from billing", "Keep economic comparisons honest", "<p>Provider costs and processing measurements are shown here. Subscription charges, quota units, staff time and infrastructure costs are separate business measures. This dashboard does not invent a profit margin.</p>")}</div>`;
}
function formats() {
  const rows = state.formats.items;
  return `<div class="notice">${e(state.formats.basis)} Status reflects the latest observed run, and may differ from the current registry.</div><section class="panel"><div class="table-heading"><h2>Observed saved formats</h2><span class="tiny">Immutable identifier + company scope</span></div>${
    rows.length
      ? table(
          [
            "Configuration / engine",
            "Customer / company",
            "Observed status",
            "Origin",
            "Runs",
            "Review runs",
            "Last observed",
          ],
          rows.map(
            (r) =>
              `<tr><td>${e(r.id)}<small>${e(r.engine)}</small></td><td>${e(r.customer)}<small>${e(r.company)}</small></td><td>${tag(r.status)}<small>${n(r.reviewed_sources)} reviewed sources</small></td><td>${e(title(r.origin))}</td><td class="num">${n(r.runs)}</td><td class="num">${n(r.review_runs)}</td><td>${e(r.last_seen.slice(0, 10))}</td></tr>`,
          ),
        )
      : empty(
          "No saved format evidence",
          "Configurations appear when imported or ingested records reference them.",
        )
  }</section><div class="grid equal" style="margin-top:20px">${panel(
    "What gets reused",
    "Declarative extraction settings",
    definitions([
      ["Known format", "Local settings + fresh validation"],
      ["New format", "Defaults first, then bounded learning"],
      ["Candidate", "Private scope; requires review"],
      ["Verified", "Reviewed generic rules may be shared"],
      ["Disabled", "Cannot silently reactivate"],
    ]),
  )}${panel("Savings need a baseline", "No invented avoided-cost totals", "<p>Compare measured learning and reuse cohorts by PDF type and page count. A cached summary incurs no new call. A learned format can still require a fresh summary call for each new statement.</p>")}</div>`;
}
function runtime() {
  const r = state.runtime;
  return `<div class="grid equal">${panel(
    "Last recorded configuration",
    r.source,
    definitions([
      [
        "Observed at",
        r.observed_at ? new Date(r.observed_at).toLocaleString() : null,
      ],
      ["Selected strategy", r.strategy],
      ["Configured model", r.model],
      [
        "Full AI enabled",
        r.full_ai_enabled == null
          ? "Not recorded"
          : r.full_ai_enabled
            ? "Yes"
            : "No",
      ],
      [
        "Dashboard mode",
        r.mode === "demo" ? "Synthetic demo" : "Authenticated internal data",
      ],
    ]),
  )}${panel(
    "Data coverage",
    "Missing data stays visible",
    definitions([
      [
        "Complete telemetry",
        `${r.telemetry_complete_runs}/${r.runs} selected runs`,
      ],
      [
        "Data source",
        r.data_source === "accounting"
          ? "Shared accounting database · read only"
          : "Telemetry / imported snapshots",
      ],
      [
        "Refresh",
        r.data_source === "accounting"
          ? "Live reads · page refreshes every 30 seconds"
          : r.last_import?.at || "No accounting import",
      ],
      [
        "Statement source",
        r.data_source === "accounting"
          ? "Current saved statements, including updates and removals"
          : r.last_import?.source || "Telemetry API / demo",
      ],
      [
        "Query ceiling",
        `${n(r.limits.maximum_query_runs)} runs; narrow filters beyond this`,
      ],
      ["PDF contents / API secrets", "Never included in analytics data"],
    ]),
  )}</div><section class="panel pad"><h2>Measurement contract</h2>${definitions(
    [
      ["Input tokens", "Includes provider-cached input where reported"],
      ["Visible output tokens", "Excludes reasoning / thinking tokens"],
      ["Thinking tokens", "Provider-reported reasoning count"],
      [
        "Scanned PDF",
        "All classified pages require OCR; mixed files are separate",
      ],
      ["CPU and memory", "Local isolated-worker measurements only"],
      ["Unknown values", "Excluded from averages; coverage shown"],
      [
        "Historical import",
        "Saved statements only; prior failed jobs cannot be reconstructed",
      ],
      ["Production worker health", "Not measured by this independent service"],
    ],
  )}</section>`;
}
const renderers = {
  overview,
  documents,
  usage,
  resources,
  customers,
  formats,
  runtime,
};
function render() {
  navigation();
  const extra = ["search", "status", "model"]
    .filter((k) => state.filters[k])
    .map((k) => title(k) + ": " + state.filters[k]);
  const firm = state.options.customers.find(
    (x) => x.id === state.filters.customer,
  );
  const company = state.options.companies.find(
    (x) => x.id === state.filters.company,
  );
  $("#selection-context").hidden = false;
  $("#selection-context").textContent = [
    "Showing " +
      (firm?.name ||
        (state.filters.customer
          ? "selected firm"
          : "all firms in this admin dashboard")),
    company?.name ||
      (state.filters.company ? "selected company" : "all companies"),
    "PDF counts and tokens use this selection",
    ...extra,
  ].join(" · ");
  content.innerHTML =
    state.analytics.summary.runs === 0 &&
    !["overview", "runtime", "documents"].includes(state.view)
      ? empty()
      : renderers[state.view]();
  $("#freshness").textContent =
    "Updated " +
    new Date(state.analytics.generated_at).toLocaleTimeString() +
    " · dates reported in UTC";
}
async function load() {
  const seq = ++state.sequence;
  state.controller?.abort();
  state.controller = new AbortController();
  const signal = state.controller.signal;
  $("#error").hidden = true;
  $("#refresh").disabled = true;
  $("#connection").textContent = "Refreshing";
  try {
    const suffix = query(state.filters);
    const [a, d, f, r, o] = await Promise.all([
      api("analytics?" + suffix, { signal }),
      ["overview", "documents"].includes(state.view)
        ? api(`documents?${suffix}&offset=${state.offset}&limit=30`, { signal })
        : null,
      state.view === "formats" ? api("formats?" + suffix, { signal }) : null,
      state.view === "runtime" ? api("runtime?" + suffix, { signal }) : null,
      api(
        "options?" +
          query({ start: state.filters.start, end: state.filters.end }),
        { signal },
      ),
    ]);
    if (seq !== state.sequence) return;
    state.analytics = a;
    if (d) state.documents = d;
    if (f) state.formats = f;
    if (r) state.runtime = r;
    state.options = o;
    $("#login").hidden = true;
    $("#authenticated").hidden = false;
    filterControls();
    render();
    $("#connection").textContent =
      state.mode === "demo"
        ? "Demo backend connected"
        : a.data_source === "accounting"
          ? "Accounting database connected"
          : "Internal backend connected";
  } catch (error) {
    if (error.name === "AbortError" || seq !== state.sequence) return;
    if (error.status !== 401) {
      $("#authenticated").hidden = false;
      $("#login").hidden = true;
      content.innerHTML = empty(
        "This selection could not load",
        "Adjust the dates or customer, then refresh. The error above explains what needs attention.",
      );
    }
    $("#error").textContent = error.message;
    $("#error").hidden = false;
    $("#connection").textContent = "Connection needs attention";
  } finally {
    if (seq === state.sequence) $("#refresh").disabled = false;
  }
}
function clearExport() {
  const link = $("#download-csv");
  if (link) {
    URL.revokeObjectURL(link.href);
    link.remove();
  }
}
function change(filters = {}, view = state.view) {
  clearExport();
  Object.assign(state.filters, filters);
  state.offset = 0;
  state.view = view;
  syncURL();
  navigation();
  content.innerHTML = '<div class="skeleton">Loading selected data…</div>';
  load();
}
async function showDocument(id) {
  try {
    const r = await api("documents/" + encodeURIComponent(id)),
      t = r.totals;
    const s = {
      runs: 1,
      tokens: Object.fromEntries(
        ["input", "output", "thinking"].map((k) => [
          k + "_tokens",
          {
            known: t[k + "_tokens"],
            complete_runs: t[k + "_tokens_complete"] ? 1 : 0,
          },
        ]),
      ),
    };
    $("#document-detail").innerHTML =
      `<div class="detail-header"><div><div class="eyebrow">DOCUMENT RUN · ${e(r.id)}</div><h2>${e(r.filename)}</h2><p>${e(r.customer)} / ${e(r.company)}</p><div class="detail-meta">${tag(r.input_type)}${tag(r.route)}${status(r.status)}<span class="tiny">${n(r.pages)} pages · ${seconds(r.duration_seconds)}</span></div></div><button class="close-button" id="close-detail" aria-label="Close document detail">Close ×</button></div><div class="detail-body">${r.reasons.length ? `<div class="notice">${r.reasons.map((v) => e(title(v))).join(" · ")}</div>` : ""}${tokenStrip(s)}<div class="grid">${panel("Recorded processing calls", "Local stages are not invented when they were not recorded", r.calls.length ? `<ol class="call-list">${r.calls.map((c, i) => `<li><span class="step-number">${i + 1}</span><div><strong>${e(title(c.stage))}</strong><small>${e(c.requested_model)} · ${e(c.provider)}</small><small>${e(title(c.evidence))} · ${c.requests == null ? "unrecorded count" : `${c.requests} request(s)`} · ${seconds(c.duration_seconds)}</small></div><div>${status(c.status)}<small>${usd(c.cost_usd)}</small>${c.error_code ? `<small>${e(c.error_code)}</small>` : ""}</div></li>`).join("")}</ol>` : "<p>No provider calls recorded. Check coverage before treating this as zero usage.</p>")}${panel(
        "Source and persistence",
        "Recorded evidence for this execution",
        definitions([
          ["Classification basis", r.classification_basis],
          ["Known charge", usd(t.cost_usd)],
          [
            "Cost coverage",
            t.cost_usd_complete ? "Complete" : "Partial / unknown",
          ],
          ["Source bytes", n(r.source_bytes)],
          ["OCR pages", n(r.ocr_pages)],
          ["Worker CPU", seconds(r.cpu_seconds)],
          [
            "Worker peak memory",
            r.peak_memory_mb == null
              ? "Not recorded"
              : n(r.peak_memory_mb, 1) + " MB",
          ],
          ["Resource scope", title(r.resource_scope)],
          ["Database persistence", title(r.persistence)],
          ["Format", r.recipe?.id || "Not recorded"],
          ["Format status", r.recipe?.status || "Not recorded"],
          ["Provenance", title(r.provenance)],
        ]),
      )}</div><section class="panel"><div class="table-heading"><h2>Token and model evidence</h2></div>${table(
        [
          "Stage",
          "Requested → returned",
          "Input",
          "Output",
          "Thinking",
          "Cached input",
          "Cost basis",
        ],
        r.calls.map(
          (c) =>
            `<tr><td>${e(title(c.stage))}</td><td>${e(c.requested_model)}<small>→ ${e(c.returned_model || "Not recorded")}</small></td><td class="num">${n(c.input_tokens)}</td><td class="num">${n(c.output_tokens)}</td><td class="num">${n(c.thinking_tokens)}</td><td class="num">${n(c.cached_input_tokens)}</td><td>${e(title(c.cost_basis))}</td></tr>`,
        ),
      )}</section><div class="chart-note">Processing success is separate from accounting approval and Tally posting eligibility.</div></div>`;
    if (!dialog.open) dialog.showModal();
    $("#close-detail").focus();
  } catch (error) {
    $("#error").textContent = error.message;
    $("#error").hidden = false;
  }
}
$("#filters").addEventListener("change", (event) => {
  const values = Object.fromEntries(new FormData($("#filters")));
  if (event.target.name === "customer") values.company = "";
  change(values);
});
$("#filters").addEventListener("submit", (event) => event.preventDefault());
$("#reset").addEventListener("click", () =>
  change(Object.fromEntries(keys.map((k) => [k, ""]))),
);
$("#refresh").addEventListener("click", () => load());
$("#theme").addEventListener("click", () => {
  const next =
    document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("ops-theme", next);
});
const theme = localStorage.getItem("ops-theme");
if (theme) document.documentElement.dataset.theme = theme;
$("#login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  state.key = $("#read-key").value;
  $("#read-key").value = "";
  load();
});
window.addEventListener("hashchange", () => {
  const view = location.hash.slice(1);
  if (views[view] && view !== state.view) change({}, view);
});
content.addEventListener("change", (event) => {
  if (event.target.id === "status-filter")
    change({ status: event.target.value });
  if (event.target.id === "model-filter") change({ model: event.target.value });
});
content.addEventListener("keydown", (event) => {
  if (event.target.id === "search" && event.key === "Enter") {
    event.preventDefault();
    change({ search: event.target.value });
  }
});
content.addEventListener("click", (event) => {
  const el = event.target.closest("button");
  if (!el) return;
  if (el.dataset.run) showDocument(el.dataset.run);
  else if (el.dataset.kind)
    change({ input_type: el.dataset.kind }, "resources");
  else if (el.dataset.day)
    change({ start: el.dataset.day, end: el.dataset.day });
  else if (el.dataset.status)
    change({ status: el.dataset.status }, "documents");
  else if (el.dataset.model) change({ model: el.dataset.model }, "documents");
  else if (el.dataset.customer)
    change({ customer: el.dataset.customer, company: "" }, "documents");
  else if (el.dataset.page) {
    state.offset = Math.max(
      0,
      state.offset + (el.dataset.page === "next" ? 30 : -30),
    );
    load();
  } else if (el.id === "search-button") change({ search: $("#search").value });
});
dialog.addEventListener("click", (event) => {
  if (event.target.id === "close-detail") dialog.close();
});
$("#export").addEventListener("click", async () => {
  clearExport();
  $("#export").disabled = true;
  try {
    const response = await api("export?" + query(state.filters), { raw: true });
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "accounting-ops.csv";
    link.id = "download-csv";
    link.className = "text-link";
    link.textContent = "CSV ready · Download";
    $("#export").parentElement.append(link);
    link.click();
  } catch (error) {
    $("#error").textContent = error.message;
    $("#error").hidden = false;
  } finally {
    $("#export").disabled = false;
  }
});
async function start() {
  navigation();
  filterControls();
  try {
    const health = await api("health");
    state.mode = health.mode;
    $("#mode-badge").textContent =
      health.mode === "demo" ? "DEMO DATA" : "INTERNAL";
    $("#demo-notice").hidden = health.mode !== "demo";
    $("#demo-notice").innerHTML =
      "<strong>Demo workspace</strong> · Synthetic activity for exploring analytics. Scan processing and costs below are examples, not your production results.";
    if (health.authentication_required) {
      $("#login").hidden = false;
      $("#connection").textContent = "Internal key required";
    } else await load();
  } catch (error) {
    $("#error").textContent = error.message;
    $("#error").hidden = false;
  }
}
setInterval(() => {
  const active = document.activeElement;
  const pendingInput =
    active?.tagName === "INPUT" &&
    (active.id === "search"
      ? active.value !== state.filters.search
      : active.form?.id === "filters" &&
        active.value !== state.filters[active.name]);
  if (
    !document.hidden &&
    !dialog.open &&
    state.analytics &&
    $("#login").hidden &&
    !pendingInput
  )
    load();
}, 30000);
start();
