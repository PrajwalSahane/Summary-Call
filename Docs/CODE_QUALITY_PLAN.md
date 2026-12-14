# Code quality and optimization plan

[COMPACT_LAYOUT_GUIDANCE.md](COMPACT_LAYOUT_GUIDANCE.md) records the disabled cloud structure-guidance stage, source-bound metadata, token accounting, and release gates.

Latest extraction implementation (15 September 2026):
[LIBRARY_EXTRACTION.md](LIBRARY_EXTRACTION.md) records the library-first bank PDF
route, whole-document AI fallback, dependency costs, corpus results, and tests.

Latest bank-only hardening results (12 September 2026):
[RELEASE_HARDENING.md](RELEASE_HARDENING.md). This covers exact money, bounded
imports, private database access, source storage, worker costs, CI and the current
182 Python / 28 JavaScript test results. It supersedes the historical scope and
completion statements below. RapidFuzz is no longer needed in the active bank-only
workflow and has been removed; invoice-era matching recommendations are historical.

Current bank-only configuration/cleanup audit (12 September 2026):
[CODE_AUDIT_2026_09.md](CODE_AUDIT_2026_09.md). It records fresh tests and measurements
against the current working tree; broader invoice-era counts below are historical.

Latest follow-up: [IMPLEMENTATION_AUDIT.md](IMPLEMENTATION_AUDIT.md) records durable
bank posting, atomic manual entries, document pagination and current measurements
(106 to 8 bulk SQL statements, 98% smaller invoice browsing response). Historical
measurements below predate these safeguards. Final checks: 156 Python tests,
23 JavaScript tests, Ruff, frontend lint and production build pass.

This supplements IMPLEMENTATION_PLAN.md. Product completeness and code quality
are separate acceptance criteria; an optimization does not complete an unavailable
GST, Vyapar or messaging integration.

## The necessity test

For each change: identify its user/correctness requirement, find existing callers,
look for an existing implementation or maintained library, identify the simplest
solution, and verify behavior and cost. Delete code when those checks demonstrate
it has no purpose. Keep financial safety and tenant isolation explicit. Do not
minimize lines by compressing logic or hiding business rules in generic wrappers.

## Work sequence

| Priority | Work | Completion evidence |
| --- | --- | --- |
| 1 | Remove unreachable UI, unused state/functions/imports and unused runtime dependencies | Reference searches, lint, build and workflow smoke check |
| 1 | Load workspace pages on demand; share authentication/layout route setup | Initial bundle comparison and authenticated/admin navigation checks |
| 1 | Index cached ledger data once per import and reuse RapidFuzz for name suggestions | Saved mapping, GSTIN, ambiguity and empty-name regressions; reproducible benchmark |
| 1 | Reduce document list payload to fields the workspace uses | Disposable Postgres tests; posting recovery still retains frozen evidence |
| 1 | Add repeatable quality tools and dependency policy | Locked dev tools, documented commands, honest lint baseline |
| 2 | Separate Review into table, editing, filtering and posting responsibilities; extract Statements upload flow | Existing behavior tests first; no changed verification/posting semantics |
| 2 | Separate main.py by domain routers and Database/supabasedb.py by repositories | Auth/error/schema contract tests before moving each domain; avoid a wholesale rewrite |
| 2 | Unify date parsing with explicit ISO storage and display/Tally adapters | Indian day-first, leap year, Excel serial, timestamp and fiscal-year cases; reject ambiguous input |
| 2 | Add cursor pagination and server-side document filters | Large tenant fixtures, stable traversal under inserts, bounded response bytes and full exports |
| 2 | Batch import writes and reconciliation queries | SQL query counts and EXPLAIN ANALYZE; atomic duplicates, audit and transaction rollback tests |
| 2 | Make React component contracts explicit and fix remaining lint findings | Full lint passes without blanket suppressions; migrate leaf modules incrementally to TypeScript if chosen |
| 3 | Review database RLS/private-schema exposure and deployment migrations | Verify the actual Supabase roles/exposed schemas; custom app JWT is not automatically auth.uid() |
| 3 | Measure real OCR, posting and reconciliation under realistic load | Representative anonymized documents and a disposable Tally company; latency, cost, accuracy and recovery evidence |

Priority 1 is the current implementation pass. Priority 2 work should be delivered
in domain-sized changes after establishing contracts; priority 3 depends on actual
deployment configuration and representative acceptance data.

## Library policy

Use React.lazy/Suspense and React Router nested routes for loading and layout.
Use the existing RapidFuzz package for fuzzy matching, Python Decimal for money,
ElementTree for XML, openpyxl/xlrd/csv for spreadsheets and asyncpg for PostgreSQL.
Retain specialist OCR providers that have active callers. Avoid adding a second
HTTP client, state manager, date framework or spreadsheet parser without evidence.
Ruff belongs in development dependencies; schema generators do not belong in the
production environment unless a real build process invokes them.

Stable means a supported release compatible with this project's Python, Node and
React versions, with a committed lockfile and passing relevant checks. Prefer
patch/minor updates within tested majors; assess major upgrades separately.

References checked for this pass: [React lazy](https://react.dev/reference/react/lazy),
[RapidFuzz process](https://rapidfuzz.github.io/RapidFuzz/Usage/process.html),
[Ruff](https://docs.astral.sh/ruff/),
[uv dependency groups](https://docs.astral.sh/uv/concepts/projects/dependencies/),
[Supabase query optimization](https://supabase.com/docs/guides/database/query-optimization).

## Baseline and results

Before this pass: initial JavaScript 691.03 kB minified / 210.44 kB gzip;
796-line Upload.jsx had no route/import; frontend lint reported 199 errors and
8 warnings (173 errors concerned missing React prop validation). Python correctness
and unused-code lint had no configured gate. Test baseline: 45 Python and 6 JS.

Implemented in this pass:

- Deleted the unreachable 796-line Upload page, the unused Review save-all action
  and state, two unused progress components, two unused confidence helpers, and
  unused imports. Statements retains the active upload workflow; saved party
  mappings still load and persist.
- All pages load lazily using React's existing APIs. Nested routes share the
  authenticated layout and retain the admin guard. Purchase/Sales switch resets
  the editor so a purchase draft cannot remain open under Sales.
- Indexed duplicate checks and calculated the median once per statement.
- Indexed cached ledger names, GSTINs, parents and tax ledgers once per import;
  used RapidFuzz's top-two search and cached repeated party searches per import.
  Saved choices take precedence; blank names, equal names and ambiguous GSTINs
  do not produce automatic guesses. Similarity scores now use RapidFuzz ratio,
  so suggestions can differ from difflib and still require human verification.
- Document lists omit frozen posting XML, token, result, company and fingerprint.
  Detail/recovery reads retain them. Date filters, ownership, revisions, audit
  and posting transitions have PostgreSQL regression coverage.
- Removed unused pdfplumber and datamodel-code-generator runtime dependencies.
  Declared the directly imported httpx and Google Auth requests extra explicitly.
  Ruff 0.16.6 and test tools are locked development dependencies. Production sync
  excludes them, and startup avoids an implicit second dependency installation.
- Added a 150,000-byte gzip startup-JavaScript budget to every frontend build.
  The check follows all static imports, so splitting a vendor file cannot hide
  startup cost. It excludes lazy pages; the first page adds its own chunk cost.

### Measurements

| Check | Before | After |
| --- | --- | --- |
| Startup JavaScript, minified | 691.03 kB | 413.13 kB (40.2% reduction) |
| Startup JavaScript, gzip | 210.44 kB | 136.37 kB (35.2% reduction) |
| Anomaly flags, 5,000 synthetic rows | 4,281.76 ms | 2.74 ms, identical flags |
| Suggestions, 200 invoices / 502 ledgers | 2,932.61 ms | 6.73 ms |
| Frontend lint | 199 errors / 8 warnings | 153 errors / 3 warnings |
| Python tests including disposable PostgreSQL | 45 pass | 50 pass |
| JavaScript behavior tests | 6 pass | 9 pass |

Timings are the median of three local runs and are synthetic algorithm checks,
not end-to-end browser or production latency. Anomaly input: ids 0–4999, dates
cycling over 28 April dates, amount `(id * 7919) % 100000`, alternating Payment
and Receipt. Ledger input: 500 numbered customer names plus Purchases and Input
CGST; 200 invoices repeat 100 distinct party names. Repeated parties benefit from
the per-import cache. Real OCR and network latency were not benchmarked.

Ruff passes across the Python source. The production build and JavaScript tests
also pass on the checksum-verified Node 24.20.0 LTS runtime. Browser smoke checks with synthetic data
passed purchase selection/review, switching to Sales, dashboard and logout/login
navigation. No real database, provider extraction or Tally posting was used.

### Stable dependency review

Compatible frontend updates include Motion 12.43.0, Recharts 3.10.1 and React
types 18.3.31. React stays on 18.3.1, Router on 7.18.3 and Vite on the patched
6.4.3 line. Node 24.20.0 LTS is the recommended runtime in `.node-version`;
the Render fallback no longer downloads Node 20.11.

The Python runtime audit initially found affected packages in click,
cryptography, idna, pyasn1, python-multipart, requests, Starlette and urllib3.
The lock now resolves click 8.5.0, cryptography 50.0.1, idna 3.19, pyasn1 0.6.4,
python-multipart 0.0.32, requests 2.34.2, Starlette 1.6.0 and urllib3 2.7.0.
FastAPI was upgraded to 0.141.1 for the compatible Starlette version. The API
and database tests pass with these versions. npm audit and pip-audit of the
exported runtime lock report no known vulnerabilities at verification time.

Release references: [Motion](https://motion.dev/changelog),
[Recharts](https://github.com/recharts/recharts/releases),
[FastAPI](https://fastapi.tiangolo.com/release-notes/),
[Starlette](https://starlette.dev/release-notes/),
[Cryptography](https://cryptography.io/en/latest/changelog/),
[Node support](https://nodejs.org/en/about/previous-releases).

### Open work and release limits

The subsequent UI pass closed the frontend lint backlog: the full command now
passes with zero errors and zero warnings. Components have explicit prop contracts,
and hooks/context definitions live separately from providers for reliable refresh.
The earlier measurement table records the optimization pass before that work.
See [UI_DELIVERY.md](UI_DELIVERY.md) for the UI changes and validation scope.

ESLint 9.39.5 is the newest compatible version in the current package ranges,
but [ESLint 9 is end-of-life](https://eslint.org/version-support/).
eslint-plugin-react 7.37.5 and react-hooks 5.2.0 declare peers only through ESLint 9.
Upgrade or replace those plugins with a tested supported configuration before
adopting ESLint 10; do not force invalid peer dependencies. This remains an
explicit development-tool maintenance task, even though npm audit is clean.

The larger module splits, date-contract migration, cursor pagination, query
batching, real deployment RLS verification and external integrations above are
still outstanding. These changes do not certify the whole product ready to ship.

### Bank review follow-through — 8 September 2026

The Review refactor now separates transaction editing and Tally XML/date logic,
replaces the incorrect fixed-height row virtualization with bounded server pages,
and removes 138 obsolete style rules. A shared ledger datalist replaces one
complete option list per row. Cached-master loading requests only ledgers and
voucher types after the linked statement company is available. Responses from
older loads cannot overwrite newer results.

Bank mutation rules live in accounting/bank_review.py. Batches use one ownership
and row-lock query, compare revisions, reject posted rows, preserve source/audit
records and update counts atomically. Revalidation no longer overwrites the
business fields it read before concurrent edits. The Tally target company is
checked and the company/ledger configuration is captured for the posting batch.
Legacy posting IDs stay unchanged to preserve duplicate protection.

See BANK_REVIEW_AND_CAPACITY.md for measured payload/query improvements, API
migration requirements, synthetic load results and remaining production gates.
Prettier 3.9.0 was used from an isolated temporary tools directory to format only
the new review files: MIT license, Node >=14 (tested with Node 24.20.0), 9.93 MB
unpacked tool size and zero production bundle cost. No project runtime dependency
or lockfile was added for the formatter. The stable release notes were reviewed at
[Prettier 3.9 release notes](https://prettier.io/blog/2026/06/27/3.9.0.html).

### Bank statement reliability hardening (2026-10-04)

Blocked drafts, versioned source issues, audited reviewer decisions and posting
source checks now share `accounting/extraction_review.py`. The existing
revalidation flag updates are shared rather than duplicated. No runtime
library was added. The measured corpus, isolated paid comparison, test evidence
and unmet launch gates are documented in
[BANK_STATEMENT_RELIABILITY_HARDENING.md](BANK_STATEMENT_RELIABILITY_HARDENING.md).
