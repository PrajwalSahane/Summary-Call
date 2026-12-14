# Accounting Ops

A separate internal dashboard frontend and Python backend, connected to the **same PostgreSQL database as the accounting app**. It reads saved statements directly and refreshes every 30 seconds while the page is active. It does not run PDF extraction, change accounting records, or connect to Tally. Local SQLite is used for export audit records and optional standalone telemetry mode.

## Run the dashboard

Configure `Dashboard/.env` as described below if it does not exist. From `/home/gecko-moria/Projects/Accounting`, start two terminals:

```bash
uv run --env-file Dashboard/.env --package dashboard dashboard serve
```

```bash
npm --prefix Dashboard/frontend ci
npm --prefix Dashboard/frontend run dev
```

Open **http://127.0.0.1:5174**. Backend: **http://127.0.0.1:8011**.

The current local setup uses real data with `DASHBOARD_LOCAL_NO_AUTH=1`, so it opens without a key prompt. This mode requires loopback access and the CLI refuses a network-wide bind. Set it back to `0` and restart to require `DASHBOARD_API_KEY` from the private `Dashboard/.env` file. With `DASHBOARD_DATA_SOURCE=accounting`, existing and newly saved statements appear directly from the accounting database; no manual import is needed. Startup never adds sample rows. The isolated demo database was removed on 4 October 2026. Synthetic fixtures remain available only for explicit development/testing.

## What is included

| View | Answers |
| --- | --- |
| Overview | PDF/run counts, digital/scanned/mixed split, known cost, provider calls, p95 processing time, three token categories, extraction paths, database-save outcomes |
| Documents | Search/filter PDFs, inspect source identity, format, outcome, requested/returned models, stages/attempts, tokens, cache use, resources and persistence |
| AI usage | Input, visible output and thinking trends; cost by stage; provider/model totals and missing-usage coverage |
| PDF resources | Digital/scanned/mixed averages for tokens, calls, cost, wall time, local CPU, peak memory, OCR pages and source size; weighted per-page comparisons |
| Customers | Billing-firm and company filters; PDFs, tokens, cost and review/failure counts |
| Format library | Observed format IDs, candidate/verified status, learning/reuse origin and review counts |
| Runtime | Last recorded model/strategy, full-AI policy, source connection and measurement coverage |

Shared date/customer/company/PDF-type filters, URL-preserved selections, CSV export, automatic 30-second refresh, light/dark mode, responsive tables and keyboard-accessible document dialogs are implemented. Dates aggregate in UTC. A “customer” currently means an accounting **firm**, with its client companies below it. The all-firms admin view can include records outside the firm signed into the accounting app. The selected scope is shown above the metrics. Firm/company filters use the authorized database directory, so a firm remains selectable after all its PDFs are deleted; selecting it shows zero PDFs and zero recorded tokens.

## Connect real data

If `.env` does not already exist, copy `.env.example` to `.env` and fill in dashboard-specific values. Preserve existing keys when a local configuration is already present. In accounting mode, the dashboard reuses the parent app's database configuration through its existing settings/connection helpers, including discrete `DATABASE_*` variables, SSL and password handling. Credentials are not copied into the frontend or returned by the API.

- `DASHBOARD_LOCAL_NO_AUTH`: `1` temporarily skips read authentication on this computer; `0` (default) requires the read key. Firm/company scope and ingestion authorization still apply.
- `DASHBOARD_API_KEY`: a long random internal **read** key; entered in the dashboard login screen and held only in page memory.
- `DASHBOARD_INGEST_KEY`: a different long random producer **write** key; never put it in the frontend.
- `DASHBOARD_ALLOWED_FIRMS`: comma-separated firm IDs, or an explicit `*` for platform administrators.
- `DASHBOARD_DATA_SOURCE`: `accounting` for direct reads from the accounting database (configured here); `telemetry` for standalone ingestion/import mode.
- `DASHBOARD_DB`: local SQLite for export auditing and standalone telemetry; it is not the statement source in accounting mode.
- `DASHBOARD_SOURCE_DATABASE_URL`: optional explicit PostgreSQL override. When blank in accounting mode, the existing accounting database settings are reused. Every dashboard connection and transaction is read-only; no schema initialization is called.

Generate each key with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. Keep `.env` private; it is ignored by Git.

```bash
uv run --env-file Dashboard/.env --package dashboard dashboard serve
```

The frontend uses port 5174 and the backend uses 8011. If changing ports, set `PORT` and `DASHBOARD_BACKEND_PORT` for the frontend process.

**Direct database mode:** every authenticated analytics/document/filter/export request reads current saved statements with firm/company scope checks. Changes and deletions are reflected on the next refresh. All available history is included unless date filters are selected, subject to the explicit 10,000-row query ceiling. Database connection errors return a visible error instead of fabricated zero totals. A processing job appears once it has a saved statement row.

**Optional standalone mode:** `DASHBOARD_DATA_SOURCE=telemetry` retains the manual importer and versioned ingestion API. For a snapshot import, configure `DASHBOARD_SOURCE_DATABASE_URL` explicitly and run `dashboard import-accounting --days 90`. These local snapshots are not combined with direct database rows, preventing duplicate usage. Direct database mode rejects telemetry ingestion rather than accepting records that would be invisible in that mode.

The existing accounting worker does not need a new emitter for saved statements to update. Exact provider attempts and CPU/RAM that were never persisted still require additional worker instrumentation; see [TELEMETRY.md](TELEMETRY.md).

Historical records do not reliably contain all failed attempts, returned model IDs, CPU, peak RAM or complete OCR usage. Missing readings stay unknown. The shared connection was checked read-only against the existing database: 46 saved statements across 4 companies were available on 4 October 2026. No accounting data was inserted, updated or deleted by the dashboard.

## Project layout

```text
Dashboard/
  frontend/               Static HTML, CSS and native JavaScript; no runtime npm packages
    scripts/dev.mjs       Local static server + /api proxy
    scripts/build.mjs     Static build and startup-JavaScript budget
    tests/                Escaping, filter and unknown-value checks
  src/dashboard/          Independent FastAPI backend
    api.py                Authentication, filtered read APIs, ingestion and export
    models.py             Validated telemetry contract
    analytics.py          Shared metric definitions and decimal cost arithmetic
    store.py              SQLite storage, scope filters, revisions and audit events
    accounting_source.py  Direct read-only accounting database queries
    import_accounting.py  Shared statement normalization and optional snapshot importer
    demo.py               Deterministic fictional data
  tests/                  Calculation, authorization, import and ingestion checks
  examples/run.json       Valid synthetic producer payload
  RESEARCH.md             Source-backed decisions and implementation boundaries
  TELEMETRY.md            Producer integration contract
  var/                    Local databases; ignored by Git
```

Python dependencies reuse the repository's existing FastAPI, Uvicorn, asyncpg and Pydantic stack. Their versions are locked in the workspace's **root `uv.lock`**; this project was already registered as a workspace member. The user's existing Python `>=3.13.15` requirement is preserved. Runtime licenses: FastAPI/Pydantic MIT; Uvicorn BSD-3-Clause; asyncpg Apache-2.0. The new frontend adds zero npm dependencies and no CDN requests. `npm ci` uses its committed lockfile.

## Validate and build

From the accounting repository root:

```bash
uv run ruff check .
uv run --package dashboard pytest Dashboard/tests
npm --prefix Dashboard/frontend run lint
npm --prefix Dashboard/frontend test
npm --prefix Dashboard/frontend run build
```

Frontend `lint` runs Node syntax checks. Backend tests use temporary SQLite files and a mocked PostgreSQL connection. They do not use production credentials or contact providers. The parent project's regression suite remains `uv run pytest`, plus its existing `Frontend` checks.

The frontend build goes to `frontend/dist/`. Deploy those static files behind an internal HTTPS reverse proxy that sends `/api/*` to this backend; the development proxy is loopback-only. Bind the backend to an internal interface only if needed. Use the organization's access gateway/SSO for per-person access and keep the shared dashboard key within the authorized team. A read key grants the backend's configured firm scope; there is no per-user role-management UI.

This version uses bounded Python aggregation over the selected data source: at most **10,000 selected statement rows** per query before normalized PDF-type, status, search and model filters. It returns an explicit error instead of silently truncating totals. Narrow the date range if that ceiling becomes routine; filter options use the same dates across all authorized customers. Add SQL rollups when needed. The format screen is an observed-history view, not an editable copy of the accounting format registry.

## Verification recorded on 4 October 2026

- Whole-repository Ruff check: passed.
- Accounting backend regression suite: 950 passed, 117 skipped under the default non-live test configuration.
- Dashboard backend: 12 boundary tests passed; one upstream Starlette/httpx deprecation warning remains.
- Existing accounting frontend: lint, 49 tests and production build passed.
- Dashboard frontend: syntax checks, 3 tests and static build passed; startup JavaScript is approximately 11 KB gzip.
- Browser checks: navigation, customer filtering, PDF/call drill-down, empty-search recovery, invalid-date recovery, resource/model/format views and narrow-screen light/dark layouts. No layout overflow was observed at the tested phone viewport.

Automated tests used synthetic data and mocked PostgreSQL connections. The requested live connection was separately inspected with read-only operational queries; live provider emissions and production deployment were not exercised.
