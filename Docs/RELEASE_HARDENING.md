# Bank release hardening — 12 September 2026

This pass protects the bank statement workflow: upload, extraction, review/edit,
export and durable Tally posting, with the authentication, team and billing
services those workflows need. It preserves the existing working tree and does
not restore invoice/GST features. Changes are local and uncommitted; nothing was
deployed and paid checkout was not enabled.

## Changes and why they are needed

### Exact money from extraction to posting

Bank amounts, balances and statement totals now use PostgreSQL NUMERIC and Python
Decimal. Model JSON is parsed with Decimal before SDK float conversion can lose
paise. Review APIs serialize decimal money as strings; frontend formatting,
editing, comparisons and Tally XML use exact integer paise. For example,
`900719925474099.11` survives import, review editing, reload and export unchanged.
Large JSON numeric inputs are rejected when binary-float parsing could already
have lost paise; callers must send decimal strings. Non-finite values and
fractional paise cannot be verified as bank amounts.

Original extraction evidence, optimistic revisions, immutable usage, deleted
content fingerprints and posting IDs remain intact. Manual retries recognize
legacy fingerprints only when the legacy float conversion preserves the exact
value. Tally balance lookup now refuses an unrelated ledger instead of using the
first returned balance. Historical precision already lost in old FLOAT storage
cannot be reconstructed; migration preserves the stored representation without
inventing or rounding evidence.

### Bounded imports and extraction

CSV and workbook rows are streamed instead of collecting all source sheets.
XLSX preflight rejects XML DTD/entity attacks, oversized expanded archives, false
cell coordinates, excessive sheets and oversized source grids before openpyxl
allocates them. Actual cells are checked independently of producer-supplied sheet
dimensions, which can otherwise silently hide transactions. Workbooks and
on-demand legacy XLS sheets are closed even on failure. The existing 10,000
record limit is enforced across the request before further matching work.

`defusedxml` 0.7.1 is the only new root runtime requirement: a stable, pure-Python
PSF-licensed package recommended by openpyxl (25.6 kB wheel, no browser cost).
Unused RapidFuzz code and its dependency were removed after checking callers;
active saved ledger mappings remain. Standard-library Decimal, csv, tempfile,
pathlib and existing openpyxl/xlrd/asyncpg cover the other changes.

PDF extraction orchestration now lives in `accounting/bank_extraction.py`.
The final overlap page was previously scheduled a second time; batching now
stops at the last page. Actual PDF/OCR page counts and every returned source page
are checked. Empty extraction results fail instead of completing silently.
Sibling extraction/summary tasks are cancelled and awaited after failure. An
already-sent model request cannot be unsent; ambiguous operations retain existing
failure/budget evidence instead of being silently restarted. Unsupported upload
types fail before extraction, and stored filenames remain within filesystem byte
limits even with long Unicode names.

### Database, jobs and source evidence

Core database DDL is separated into `Database/schema.py`; startup schema changes
are transactionally serialized with advisory locks. Concurrent startup is tested.
Bank migrations track exact-money conversion and restricted database access;
billing migration 006 adds cleanup tracking and partial job-state indexes.

The API verifies custom app JWTs. Direct browser database roles are therefore
revoked from all 30 active app tables, with RLS enabled. This protects tables
without pretending the app JWT automatically maps to Supabase auth.uid(). The
application database role must own these tables or have the intended privileged
server access. Existing custom RPCs, role memberships and exposed schemas in a
real Supabase deployment still need inspection.

The billing worker only selects teams that could exceed a seat allowance;
authoritative entitlement checks and firm locks still make suspension decisions.
Failed/expired source cleanup is bounded to 100 due jobs, waits for leases, and
marks successful cleanup so old jobs are not rescanned forever. Failed filesystem
cleanup remains retryable; completed source evidence is retained.

Startup checks evidence-directory writability. Production rejects relative paths
and the source Docs directory, including descendants and paths resolving into it.
`render.yaml` declares a private persistent disk at `/var/data`, with evidence in
`/var/data/bank-evidence`. This changes the proposed Render service to Starter
because persistent disks require a paid service. It has NOT been provisioned;
review the service/disk cost before deploying. A writable path alone does not
prove its underlying volume survives a deploy.

### Browser requests and reproducible builds

API and local bridge calls have explicit timeouts. A transient token-refresh
failure does not erase the session; quota errors preserve their structured detail.
A posting timeout remains uncertain and follows durable recovery, rather than
blindly submitting vouchers again.

Python 3.13.15, Node 24.20.0 and uv 0.12.5 are pinned. Render's fallback Node
archive is checked against official SHA-256 sums before extraction. Windows bridge
runtime/build requirements now come from the workspace lock with hashes, in a
separate build environment. Its script checks native command exit codes. The lock
includes PyInstaller 6.22.2 (GPL with bootloader exception), its build dependencies,
and Windows Pillow 12.3.0 (HPND) and pystray 0.19.5 (LGPL-3.0). These support the
existing Windows executable/tray workflow; they add no frontend payload. The build
artifact size and Windows runtime compatibility remain unmeasured locally.

GitHub Actions runs locked application checks against disposable PostgreSQL and
has a Windows executable-build job. Action revisions are pinned with read-only
repository permissions. YAML, shell syntax and exported lock consistency were
checked locally; the workflow itself has not run on GitHub yet.

## Verification and measurements

All automated database work used an explicitly disposable PostgreSQL 16 container
with isolated schemas and dotenv disabled. No production database, real customer
statement, live Tally company or payment provider was used.

| Check | Result |
| --- | --- |
| `uv run ruff check .` | Passed |
| `uv run pytest` with explicit disposable URL | 182 passed, no skips, 98.48 s |
| Final storage-path regression after tightening descendants | Passed |
| Frontend `npm run lint` | Passed, zero lint findings |
| Frontend `npm test`, Node 24.20.0 | 28 passed, no skips |
| Frontend `npm run build` | Passed, startup bundle below 150 kB gzip budget |
| Python advisory audit, root + Windows/build pins | 73 pins; no known vulnerabilities reported |
| npm advisory audit | 345 dependencies; no known vulnerabilities reported |
| Database + source restore drill | Passed |

Advisory results are a point-in-time check, not a security certification. The
working-tree `git diff --check` additionally reports 4,410 whitespace findings in
29 files, overwhelmingly existing CRLF endings (confirmed against the saved
baseline where captured). These were not normalized across unrelated files, and
that optional whitespace check is not green. The required lint/test/build checks
above pass without disabling rules.

The full suite covers firm/company and inactive-member rejection, quota/seat races,
webhooks and lifecycle state, duplicates/retries, held results, exact money,
extraction cancellation/page boundaries, import and HTTP-body limits, posting
recovery, migration repeatability and direct browser-role denial. Provider behavior
is mocked; these checks do not substitute for external sandbox acceptance.

Browser checks used the real built frontend and backend with synthetic records:
login, dashboard, review edit/save/reload of the large exact amount, compact
narration filter, statement-list transaction filtering/clearing and billing plans.
No browser warnings/errors were observed. The temporary browser, demo server and
database are removed after verification.

| Representative local measurement | Before this pass | After |
| --- | --- | --- |
| Billing worker, 1,000 synthetic single-member firms | 8,015 SQL statements; median 4,673.57 ms | 15 SQL statements; median 10.42 ms |
| XLSX, 5,000 synthetic rows, median parsing time | 1,987.0 ms | 2,681.1 ms |
| Same XLSX, median peak traced Python allocations | 7.66 MiB | 7.23 MiB |
| Initial JavaScript, minified / gzip | 419.55 / 139.03 kB | 419.99 / 139.15 kB |

Worker and XLSX medians use three local runs against saved pre-change source.
The XLSX security preflight costs about 35% more parsing time in this fixture;
its purpose is bounded, reliable handling of untrusted workbooks. The memory
reduction is modest. These are synthetic measurements, not production latency
or accuracy guarantees. The frontend byte increase pays for exact-money support.

## Migration and release procedure

1. Take both a database backup and a source-evidence backup. A code backup alone
   cannot restore usage/payment records or uploaded statements. Preserve the
   Windows posting journal separately. Use a protected PostgreSQL connection
   profile and `pg_dump --format=custom`, plus a private archive/snapshot of
   DOCS_DIR. Pause writes and drain processing before taking a coordinated pair;
   record checksums and the corresponding code/lock revision.
2. Restore that pair into disposable infrastructure first. Use `pg_restore` into
   an empty test database and extract evidence into a separate private directory.
   Verify source hashes, exact bank amounts, immutable usage, migration markers
   and permissions. The local drill did this with a synthetic CSV and confirmed
   all five properties; it does not validate a hosting provider's backup service.
3. Start the new backend under a maintenance window with checkout/processing
   disabled. Startup applies bank migrations 001/002 and billing migration 006
   before the worker starts. NUMERIC conversion can lock/rewrite large tables;
   measure against a restored copy of the actual database before release. An
   invalid historical non-finite amount causes an atomic migration failure and
   needs evidence-based operator correction, not deletion or a swallowed error.
4. Deploy frontend and backend together: decimal money is now a JSON string API
   contract. Reload existing browser sessions. Confirm current migration rows,
   `/api/health`, worker logs, authorized read/export and posting recovery before
   enabling imports. Check old source links after moving evidence storage.
5. Keep Razorpay checkout disabled until configured plan amounts/currency/interval,
   raw-body webhooks, reconciliation jobs and a complete test-mode purchase-to-usage
   flow pass. No such provider environment is available in this session.

Rollback first disables new checkout and processing through the existing rollout
switches, while retaining read/export and posting recovery. Preserve the current
NUMERIC schema, immutable usage, payment evidence, access restrictions and source
files. Do not downgrade money columns to FLOAT or restore an old database over
new accounting activity. A code rollback must understand decimal strings and the
current schema; otherwise use a forward fix. Retain failed/ambiguous job and
payment evidence for reconciliation.

## Remaining acceptance boundaries

- Run the Windows CI build and exercise the installed bridge against a disposable
  Tally company: correct company/ledger, exact values, duplicate prevention,
  interrupted response and recovery. The user has no test environment yet.
- Run the Razorpay test-mode workflow above before enabling paid checkout.
- Measure real OCR accuracy/cost, large-tenant migration duration and load with
  authorized representative fixtures; local synthetic checks cannot establish them.
- Verify deployed disk persistence/restoration, Supabase roles/RPC exposure, and
  alerts for webhook failure, pending-payment age, reconciliation failures, quota
  denials, held-job age and processing-budget use. Logs alone are not configured
  monitoring.
- Replace or upgrade the React lint plugins in a separately tested change to move
  off ESLint 9, which is EOL. Current plugins' peer ranges do not support ESLint 10;
  forcing incompatible peers was deliberately avoided. A clean audit does not
  remove this maintenance requirement.

This is a tested hardening pass, not a claim that every code block is optimal or
that external integrations are production-certified. Avoid speculative rewrites;
continue with measured bottlenecks and concrete workflow regressions.

## Primary references checked

- [openpyxl security](https://openpyxl.readthedocs.io/en/stable/) and
  [streaming/dimensions](https://openpyxl.readthedocs.io/en/stable/optimized.html)
- [defusedxml 0.7.1](https://pypi.org/project/defusedxml/0.7.1/)
- [Python 3.13.15](https://www.python.org/downloads/release/python-31315/) and
  [Node 24.20.0](https://nodejs.org/en/blog/release/v24.20.0)
- [uv 0.12.5](https://github.com/astral-sh/uv/releases/tag/0.12.5) and
  [GitHub integration](https://docs.astral.sh/uv/guides/integration/github/)
- [PyInstaller changes](https://pyinstaller.org/en/latest/CHANGES.html) and
  [Pillow 12.3.0](https://pillow.readthedocs.io/en/stable/releasenotes/12.3.0.html)
- [Render persistent disks](https://render.com/docs/disks)
- [ESLint support](https://eslint.org/version-support/) and
  [React lint plugin releases](https://github.com/jsx-eslint/eslint-plugin-react/releases)
