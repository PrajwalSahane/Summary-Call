# Bank-only code and configuration audit — 12 September 2026

This pass improves configuration ownership, removes proven dead code, and checks
the current bank upload → review → export/post workflow. It preserves the existing
working-tree changes. Earlier invoice-era reports are historical, not evidence of
the current release's feature coverage.

## Implemented changes and why they exist

| Area | Change | Workflow/correctness reason |
| --- | --- | --- |
| Backend configuration | One root-relative dotenv loader, typed immutable settings, versioned `config.toml` | Launching from another directory must not silently select different credentials/defaults; invalid limits must fail clearly |
| Database connection | Standard-library URL parsing; preserve literal discrete passwords; honor TLS modes; require TLS for remote hosts by default | Encoded credentials, IPv6 and connection security must work predictably |
| Database pool | Serialize initial pool creation and allow retry after a failed creation | Simultaneous first requests must not allocate/leak several pools |
| Entitlements | Central operational settings; skip test-firm lookup when testing cannot apply | Keep production quota reads bounded without weakening grants, usage locks or development-only checks |
| AI | One lazy Gemini client and shared token accounting | CSV/Excel imports and application imports do not need a Gemini client; extraction and summary share the same provider settings |
| Frontend | One public config module; reuse native currency formatter | Google sign-in and polling use consistent values; formatting thousands of rows avoids constructing thousands of formatters |
| Scripts | Remove obsolete Contra backfill; update the benchmark to use current mutation rules; add a read-only config checker | Operator tools must not bypass revisions/audit, and config diagnosis must not call live services |
| Documentation | Backend, frontend and bridge examples; configuration ownership guide | Secrets, public browser settings and Windows-local settings have different owners |

See [CONFIGURATION.md](CONFIGURATION.md) for the full key reference. Existing
environment variable names remain valid overrides. The actual root `.env` values
were not rewritten or copied into source control.

### What goes where

- **`.env` / deployment environment:** secrets, database address, deployment mode,
  CORS origins, provider identifiers/model, persistent source directory, explicitly
  temporary development overrides.
- **`config.toml`:** non-secret operational defaults, including DB pool sizes,
  token lifetimes, extraction batching, operational processing budgets and rollout
  switches. Environment variables may override them for a deployment.
- **Database migrations/tables:** prices, allowance policy, paid periods, grants,
  payment evidence, immutable usage and membership state. These are not environment
  switches that an application restart may reset.
- **Frontend config:** public build-time values only. `VITE_*` values are available
  to browser users; never place an API key or signing secret there.
- **Bridge desktop settings/process environment:** local Tally connection, token
  and durable posting journal. The bridge is a separate Windows program and does
  not load the backend `.env`.

The configuration checker found these unused names in the current root `.env`:
`GOOGLE_CLIENT_SECRET`, `LOG_FILE_LEVEL`, `LOG_LEVEL`, `LOG_TO_FILE`,
`PLATFORM_ANALYTICS_API_KEY`, `RATE_LIMIT_PLATFORM_ANALYTICS`.
They have no current application consumers. Check external launch wrappers before
removing them locally. Old invoice and Stripe settings are also absent from the
new examples; migrated historical payment columns are retained.

### Removed code and retained boundaries

Reference searches covered source, routes, scripts, tests and documentation before
these removals:

- `scripts/backfill_contra.py` and its legacy `bulk_update_transactions` path.
  Its remaining use was the historical benchmark, which now exercises
  `accounting.bank_review.mutate`. Active bank edits keep revision checks, ownership,
  audit records and posted-row protection.
- Unused database helpers `get_user_firm_id`, `get_effective_firm_id`,
  `upsert_ledgers`, and `list_ledgers`.
- Unused API wrappers `_require_caller` and `_require_transaction_owned`.
  Active routes continue using the existing caller/company/statement guards.
- Unused AI helpers `_norm_tx_type`, `extract_markdown_pages_via_library`, and
  `apply_contra_to_adapted_txns`; unused processing `safe_status` wrapper.
- Unused frontend date-filter parsing helpers and the React template SVG.
- Seven tracked Python bytecode cache files, including old SQLite/Gemini caches.
  No script references them; Python recreates needed caches from source and they
  are already covered by `.gitignore`.
- Duplicate dotenv loading, eager Gemini clients, token-count helpers, ad hoc
  settings parsers and the obsolete `APP_URL` entry in the Render blueprint.

No accounting tables, historical usage, source evidence or migration backfills
were deleted. Authentication, financial Decimal handling, duplicate checks,
optimistic revisions and posting idempotency were not replaced with shortcuts.

Retained scripts have concrete purposes:

| Script | Purpose / execution boundary |
| --- | --- |
| `scripts/render-build.sh` | Deployment frontend/backend build; still referenced by Render |
| `scripts/billing_admin.py` | Versioned billing migration/backfill and operator maintenance |
| `scripts/benchmark_bank_review.py` | Synthetic API/database measurements; explicit disposable database only |
| `scripts/ui_demo.py` | Isolated synthetic browser preview; private schema and temporary uploads |
| `scripts/check_config.py` | Configuration validation and unused key names; no provider/database connection |
| Bridge build/icon scripts | Windows packaging and generated application icon |
| Bridge `probe_tally_until_ok.py` and `scripts/test_dummy_voucher.py` | Documented manual diagnostics; excluded from automatic tests against live Tally |

### Library decisions

No dependency was added, upgraded or removed in this pass. Existing lockfiles were
preserved. `urllib.parse` replaces hand-written connection parsing; `tomllib` reads
TOML; existing Pydantic validates values; the browser's `Intl.NumberFormat` handles
currency display. These add no new dependency license or installation cost.

Keep the active `csv`, openpyxl/xlrd, PyMuPDF, OCR SDK, RapidFuzz, asyncpg, Argon2
and JWT implementations. They serve actual format, extraction, matching, database
or security requirements. A different OCR or date package would require document
accuracy/compatibility evidence before replacement. No new claim about dependency
vulnerability status is made by this pass; security advisories were not re-audited.

## Verification

Baseline: 118 Python tests passed with a disposable PostgreSQL 16 database.
Final result: **144 passed, zero skipped**, including 26 new configuration/database
test cases, in 66.64 seconds.

| Command | Result |
| --- | --- |
| `uv run ruff check .` | Passed |
| `uv run pytest` with disposable `ACCOUNTING_TEST_DATABASE_URL` | 144 passed |
| `npm run lint` in `Frontend` | Passed |
| `npm test` in `Frontend` | All 6 test files passed |
| `npm run build` in `Frontend` | Passed, including startup bundle budget |
| `uv run python scripts/check_config.py` | Passed; reported only unused key names, no service connection |

The test database was a new Docker container bound to loopback with synthetic
credentials. `ACCOUNTING_TEST_DATABASE_URL` was supplied explicitly. Tests disable
dotenv before application collection; provider behavior is mocked. The container
was removed after verification. No production database, live OCR/payment service
or live Tally company was used.

New coverage includes:

- Config precedence, root-relative dotenv loading, environment changes and secret-safe errors.
- Unknown TOML keys/sections, prohibited secrets, pool bounds and invalid budgets.
- Production CORS and explicit development-only testing entitlements.
- Encoded/literal database passwords, IPv6, invalid addresses and TLS modes.
- Eight concurrent initial pool requests, retry after connection failure and an
  actual configured pool connection to the disposable PostgreSQL instance.
- Lazy/shared Gemini client and bounded SDK retries.
- Frontend public-value filtering, polling defaults and unchanged currency output.

The existing suites additionally exercise authentication, cross-firm/company
access, active membership, billing fulfillment, concurrent admission/seats,
idempotency, held results, review revisions, source evidence, and posting recovery.
Passing them does not replace a sandbox purchase or Windows/Tally acceptance run.

### Measurements

| Check | Before this pass | After |
| --- | ---: | ---: |
| Format 10,000 amounts; median of five local Node runs | 211.30 ms | 5.88 ms |
| Normal entitlement status DB reads, testing override inactive | 5 | 4 |
| Startup JavaScript, minified | 419.42 kB | 419.55 kB |
| Startup JavaScript, gzip | 138.91 kB | 139.03 kB |

The formatter benchmark uses `fmtINR(i * 13.37)` for 10,000 values, with identical
output verified by behavior tests. This is an isolated algorithm result, not a
page-load speed claim. The status query count is checked using a mocked connection.
The small bundle increase comes with the shared public configuration; the build
remains below its existing 150,000-byte gzip startup budget.

Re-ran the existing review benchmark with 10,000 synthetic firms, 104,990
transactions, a 5,000-row large statement, 400 requests, concurrency 20 and pool
size 8. It reported zero errors, 166.3 requests/second, p50 108.70 ms,
p95 185.06 ms and p99 306.10 ms. The current guarded 100-row mutation issued 11 SQL
statements. A full 5,000-row response was 2,886,716 bytes versus 20,920 bytes for
the current 50-row page; pagination already existed before this pass.

These are single-machine, in-process HTTP measurements. They include real
PostgreSQL, JWT/session checks and ownership reads, but exclude internet latency,
TLS, uploads, OCR and Tally. They do not establish production capacity for 10,000
simultaneous customers. Python 3.13.15 and the host's Node 26.7.0 were used; Node 24 LTS
remains the repository's recommended frontend runtime.

## Market research and launch recommendations

Primary product documentation checked on 12 September 2026:

| Product observation | Recommendation for this project |
| --- | --- |
| TallyPrime already imports supported bank-portal CSV/Excel files and supports voucher creation/reconciliation. Its bank statement importer excludes PDFs and CSV/Excel converted from PDFs. [Tally documentation](https://help.tallysolutions.com/bank-statement/) | Focus the launch on accurate PDF extraction, evidence-backed review and safe voucher posting through the bridge. Do not describe exported PDF-derived CSV as compatible with Tally's native bank statement importer. |
| Dext provides bank-account selection, description/amount/date search, customizable columns and selected/all transaction exports. [Dext documentation](https://help.dext.com/en/articles/702266-how-to-view-and-export-bank-transactions-in-dext) | Polish the existing review/filter/export flow. Saved views and account-level period coverage are useful next additions; email/document-request automation can wait. |
| DocuClipper prices by successfully processed pages, shares pages across users and advertises reconciliation/security features. [DocuClipper pricing](https://www.docuclipper.com/pricing/) | Keep your agreed transaction-unit pricing, but measure OCR pages, tokens and retries behind it. Show operational limits clearly on Max; validate margins with observed usage before expanding paid acquisition. Vendor claims are not independent accuracy/security verification. |

These are product-positioning inferences, not customer-demand research or a market
size estimate. The best next validation is a small pilot with 3–5 accounting firms.
Measure corrections per 100 rows, missing/duplicate rows, balance reconciliation,
time from upload to verified posting, and processing cost per accepted statement.
Use consented/anonymized documents and synthetic fixtures in automated tests.

### Priorities for the next implementation steps

1. **Persistent evidence and restore drill before launch.** `render.yaml` currently
   uses a free service and writes to `/opt/render/project/src/Docs`. Render documents
   its filesystem as ephemeral without a persistent disk, available on paid
   services. Source files could be lost across redeploys/restarts even when the
   database survives. Configure private durable storage, verify old PDF access and
   test restoring both DB and source files. A disk is the smallest single-instance
   option; shared private object storage becomes relevant for multiple instances.
   [Render disk documentation](https://render.com/docs/disks)
2. **A measured extraction acceptance set.** Build bank-format fixtures with
   expected rows, dates, Decimal amounts, page references and balance totals.
   Include scan quality, split-page narration, duplicates and missing pages.
   Existing safety tests do not measure real extraction accuracy.
3. **Complete the Tally/checkout acceptance runs.** Test Windows installation,
   company selection, ledger mismatch, interrupted posting and journal recovery
   against a disposable Tally company. Separately run Razorpay test-mode purchase,
   verified webhook, usage, renewal/cancellation and recovery with a functioning
   worker. Keep checkout disabled until those gates pass.
4. **Review completion and cost visibility.** Add useful operational views for
   unresolved rows, missing statement periods, held-job age, pending payments,
   worker failures and page/token/retry consumption. Reuse existing counters and
   rules; do not add another analytics platform before a concrete need.
5. **Small module splits after behavior contracts.** `main.py` and
   `Database/supabasedb.py` still combine many responsibilities; Statements still
   includes upload coordination. Move one router/repository/UI responsibility at
   a time. Keep one mutation/entitlement implementation. A wholesale framework or
   state-manager replacement has no demonstrated benefit here.
6. **Deployment and dependency follow-through.** Verify actual Supabase role/schema
   exposure, migration privileges and backup retention in the deployed environment.
   Add CI using the committed Python/Node versions and a disposable PostgreSQL
   service. Review dependency advisories and bridge packaging separately; this
   Linux run does not verify the Windows installer or deployed access policies.

Keep invoices, GST integrations, bank feeds and messaging outside the initial
bank-only launch until these acceptance measurements are dependable.
