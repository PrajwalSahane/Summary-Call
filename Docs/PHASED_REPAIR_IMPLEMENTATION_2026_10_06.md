# Application audit repair implementation — 6 October 2026

This change implements the application-side controls in the approved six-phase plan. It preserves existing IDs, memberships, source evidence, posted remote IDs, billing identities, and audit references. It adds no queue service or runtime dependency. The application uses PostgreSQL leases and its existing jobs table, standard-library SMTP, and the bridge's SQLite journal.

**Deployment is gated on external acceptance below. Automated tests do not establish SMTP delivery, supported-browser behavior, a working Windows package, real Tally outcomes, Razorpay acceptance, or an off-host disaster restore.** Full-document AI, local OCR, and checkout remain disabled. One persistent application instance is supported.

## Review map and regression evidence

| Finding / gap | Implemented behavior | Main regression evidence |
|---|---|---|
| R01 | Random persistent local pairing secret; loopback binding; explicit origins; authenticated Tally routes; minimal public health. Firm-admin enrollment expires after ten minutes and is single-use; revocation denies cloud claims and results. | `test_bridge_repairs.py`, bridge enrollment tests in `test_phased_repairs.py` |
| R02 | Browser result endpoint returns 410. The assigned bridge fetches frozen XML and reports directly with its private credential. SQLite persists results before reporting; background acknowledgment retries never call Tally. | Posting/browser forgery tests; lost-ack bridge test |
| R03 | Reread durable state after an uncertain commit; retain evidence if the database cannot establish ownership. Cleanup locks terminal jobs and rechecks statement and active-job references. | Lost commit acknowledgment and unknown-database tests in `test_repair_boundaries.py`; billing cleanup tests |
| R04 | Company-scoped confirmed bank-account mapping and revision; posted XML must use its bank ledger. Changes require reconfirmation. No last-four-digit ledger inference. | Wrong-ledger/mapping-revision tests; bank-review verification tests |
| R05 | Immutable imported identity; same-account posted/pending duplicate checks. Specific repeated rows require an active firm administrator's audited reason and revision-bound, single-use approval. Pending matches cannot be overridden. | Duplicate approval/revision tests and concurrent posting tests |
| R06 | Preserve deleted-row issue history; dependent issues become superseded only after the deletion decision is resolved. Existing orphan issues follow the same rule. | Deleted-row issue regression; extraction-review tests |
| R07, R14 | Summary retry is a durable admitted job, shares kill switch/budgets, allows one active attempt, blocks posting, and rechecks row/posting state before applying results. Provider usage survives a discarded result. | Summary queue/retry tests; worker fencing and posting tests |
| R08, R10, R25 | Canonical trimmed/lowercase email; collision quarantine; partial database uniqueness; blank-password rejection. No email-only Google linking. Legacy linked passwords are invalidated; linking requires verified email and fresh password proof. | Canonical concurrent signup, explicit linking, whitespace password, legacy migration tests |
| R09 | Referenced members are tombstoned; their audit identity remains. Last active administrator cannot be removed. | Referenced-user/last-admin test; database access tests |
| R11, R12 | Master XML uses decimal-string helpers. Tabular excess precision is rejected rather than rounded. | Frontend master XML large-value/precision tests; money and workbook tests |
| R13, R24 | Sheet coverage, omitted-sheet review, source sheet/row coordinates, INR/account confirmation. Explicit foreign currency and multiple account/transaction sheets reject with splitting guidance. Headers beyond the supported scan window are recorded as omitted sheets. | Workbook omissions, mixed account/currency, source coordinate tests |
| R15 | Inline date editing uses the existing ISO date-input conversion. | Frontend bank-statement date tests; browser acceptance remains below |
| R16 | Authorized original-source download for CSV/XLS/XLSX/PDF, with hash verification when recorded; separate PDF preview and document-specific instructions. | Parameterized source-download, cross-firm, and hash mismatch tests |
| R17 | Tally provider remounts by authenticated identity; preferences/caches are scoped by user/firm/company. Posting uses the confirmed account mapping. | Frontend association/isolation tests; browser login-switch acceptance below |
| R18 | Thirty-day draft tombstones, authorized restoration, retained audit references, source/derivative cleanup only after reference checks. Failed deletion remains retryable. | Retention boundary, shared-source, failed-purge, restoration tests |
| R19 | Provider attempts independent of statement creation; failed/unknown/cached work included. Legacy totals retain an unattributed cumulative remainder rather than dropping retry usage. | Dashboard SQL aggregation and historical telemetry tests |
| R20–R22 | Separate bounded readiness, startup configuration validation, singleton protection, independent operational duties, deduplicated SMTP alerts, audited dead-letter retry commands. | Lifespan, billing worker, storage and settings tests; deployment checks below |
| R23 | Bounded thread execution for hashing and Google certificate verification. | Event-loop progress test and auth tests |
| G01–G02 | Fsynced admitted files/manifests; transactional claims, heartbeat leases, generation fencing, persisted stage results. Reload lists durable jobs. Browser stores associations only. Cooperative cancellation and explicit paid retry. | Password-PDF admission, interrupted-provider restart, stale-worker, retry-consent, upload-association tests |
| G03–G06 | Pending verified signup, password recovery, verification resend, recipient-bound seven-day invitations, rotating hashed refresh families in HttpOnly cookies, origin checks and logout revocation. | Identity/session/invite/reset/link/resend tests |
| G07 | Persistent disk, single instance and worker, mutation checkpoint, coordinated backup with schema and hash manifest, restore verification. | Local disposable backup drill; off-host acceptance still open |
| G08 | Disabled full-document AI/OCR remain explicit safe rejection paths. Config-first structure and summary work can still incur provider charges. | Existing extraction/routing/release-scope tests |
| G09 | Operator-only quiescent voucher reconciliation by stable remote ID. Contradictory/unmatched entries remain locked. Proven-unsent release invalidates the old dispatch in server and bridge state. | Individual-voucher and active-dispatch/quiescence tests; Tally acceptance still open |
| G10 | Checkout stays disabled. Automatic ledger creation filters existing names and omits opening-balance/bill-wise changes. | Existing billing/idempotency and master XML tests; Windows/Tally/Razorpay acceptance still open |
| G11–G12 | Job failure/usage telemetry, operational status and retry commands, statement-revision pagination, paginated issues, bounded summary responses, streamed CSV exports and database Dashboard aggregates. | Pagination conflict/export tests; aggregation above 10,000 statements; measurements below |

The normal test suites hold expected-safe assertions. The earlier audit's characterization probes are historical evidence, not release tests. “Every possible outcome” cannot be established by these finite tests; the table identifies the implemented safeguards and the acceptance boundaries.

## Local verification

Run with an explicitly disposable `ACCOUNTING_TEST_DATABASE_URL` and `PYTHON_DOTENV_DISABLED=1`. Tests block external network services and use synthetic financial input. Do not substitute production credentials or a live Tally company.

- Full backend: **1,108 passed, one skipped** in 321.41 seconds. Later bridge/identity refinements and additional operational regressions were checked with focused suites below.
- `uv run ruff check .`: passed.
- Frontend: lint, **52 tests**, production build and the existing startup-budget gate passed. Startup JavaScript is **428.84 kB / 141.93 kB gzip**, below the unchanged 150 kB gzip limit (pre-change gzip baseline: 140.30 kB).
- Dashboard frontend: lint, three tests and build passed; startup JavaScript 11,387 bytes gzip.
- Local PostgreSQL 17 backup drill: restored 10,006 statements and 10,100 transactions; verified five source hashes and repair schema versions 001–006. The local dump was created with PostgreSQL's own `pg_dump`, restored with `pg_restore` into a new disposable database, and destroyed after verification. This was not an off-host or Windows test.

### Measurements

Synthetic local PostgreSQL, five sequential samples, 10,000 review rows, 50-row pages. Network/TLS latency is excluded. Current workspace code is compared with the pre-change `HEAD` read implementation against the same disposable dataset.

- Prior page response: 23,027 bytes; median 21.03 ms; two data SELECTs.
- Revision-bound page response: 23,047 bytes; median 21.71 ms; three data SELECTs, including statement revision. Each read remains a repeatable-read snapshot.
- Durable admission for a synthetic 100-row CSV: 21.23 ms including source synchronization; local worker completion: 122.45 ms. No provider was invoked.
- Dashboard's first aggregate implementation took 32.41 seconds over 10,005 statements. Disabling unnecessary JIT reduced that to 11.59 seconds; consolidated grouping removes repeated population scans. Final aggregation took **729.46 ms in four queries**, returning 8,449 bytes for 10,005 runs. These measurements do not certify production capacity.

- Maximum supported 10,000-row CSV: durable admission 11.34 ms; local extraction/stage persistence 835.33 ms. It correctly entered `held` because the synthetic firm had insufficient transaction entitlement. The backup preserved that held job and both its source copies. No provider was invoked.

## Migration and deployment runbook

1. Confirm a persistent source directory, PostgreSQL credentials with the existing private-schema/RLS privileges, TLS-authenticated SMTP, an HTTPS `APP_PUBLIC_URL`, exact CORS origins, and OpenRouter key/model for enabled config-first processing. Keep checkout, full-document AI, and OCR disabled. Set `APP_INSTANCES=1`, `WEB_CONCURRENCY=1`; the process also holds a singleton PostgreSQL advisory lock.
2. Stop new posting and drain known provider work. Preserve the old bridge journals and pending batches. A timeout or absent voucher is not proof that a request was unsent.
3. Before applying migrations, run the read-only preflight against the intended database/schema and persistent sources. Protect its output because it contains email/account metadata:

   ```sh
   uv run python -m accounting.operator preflight --sources /var/data/bank-evidence
   ```

   This requires an explicitly supplied `ACCOUNTING_OPERATOR_DATABASE_URL`; it never initializes a database. Review email collisions, missing original/working source files, pending batches and accounts requiring confirmation. Do not merge identities, invent evidence, or clear pending batches. Resolve collision ownership through an operator-verified recovery procedure before clearing quarantine.
4. Take and verify a coordinated backup. Deploy backend support and its advisory-locked additive migrations, then the frontend and upgraded bridge within a maintenance cutover. Migration 006 adds restricted recovery-session scope. Legacy access/refresh tokens must sign in again; browser posting acknowledgments remain rejected. Existing unverified password users receive a restricted recovery session after password proof; it cannot access application data. They must prove mailbox ownership and choose a new password. Legacy Google-linked users retain their IDs/data and may establish a password only through verified recovery.
5. Firm admins enroll each bridge from Settings after saving its local pairing token. The ten-minute enrollment code is single-use. The server retains only the cloud credential hash; the Windows bridge protects its private copy for the current Windows user. Never copy it into browser settings. Revoking a bridge prevents subsequent claims/results but cannot undo an already dispatched Tally request. Re-enrollment is blocked while its journal has unresolved cloud outcomes, so replacing credentials cannot strand the result outbox.
6. Confirm each statement's bank account/currency and bank-ledger mapping. Historical mappings are not guessed. Posted history and existing remote IDs remain unchanged.
7. Point the deployment probe to `/api/ready`. `/api/health` is liveness only. Readiness checks schema, database, persistent storage and both worker heartbeats, without paid provider calls. Validate external SMTP delivery and operational alerts before admitting users.
8. Check the external acceptance table before enabling posting or paid checkout. Rollback may retain additive tables and tombstones, but must not re-enable legacy refresh acceptance, email-only Google linking, or browser-authoritative posting results. If an old binary lacks those protections, keep the application in maintenance until a safe rollback build is available.

Dashboard uses security-invoker views `accounting_usage_calls` and `accounting_usage_runs` plus read-only functions `accounting_report(text)` and `accounting_input_type(jsonb)`. Its database role needs the applicable SELECT/EXECUTE permissions under the existing private-schema/RLS policy. Never grant these views to anonymous/public clients. Check actual deployment role behavior: privileged disposable tests do not demonstrate production RLS configuration. Live analytics use aggregates and bounded pages; the legacy explicit snapshot importer retains its documented 10,000-record safety limit.

## Backup and restore

Use an operator environment with PostgreSQL client tools compatible with the server, restricted filesystem permissions, and enough free space outside the evidence directory. Keep database credentials in the operator environment. `ACCOUNTING_OPERATOR_DATABASE_URL` must select the same database/schema as the application.

1. Pause mutations using `uv run python -m accounting.operator pause --actor OPERATOR --reason 'Consistent backup checkpoint'`. Wait for running work to drain. Stop the application and bridge writers; retain their journals. Running cleanup and requests must have exited before taking the checkpoint. Queued/held/retry-required records are included in the backup and remain recoverable.
2. Create a new archive: `uv run python -m accounting.backup create --sources /var/data/bank-evidence --output /secure/backup/accounting.tar.gz --writers-stopped`. The command requires the persisted checkpoint and no processing jobs. It includes a custom-format database dump, sources, SHA-256 hashes, and schema versions; checks that sources did not change during the dump; and synchronizes the archive before reporting success.
3. Transfer the archive through the organization's approved encrypted backup channel to access-controlled off-host storage. Compare the reported archive hash after transfer. Retain any encryption recovery keys separately. No off-host destination or credentials are configured by this change.
4. Restore to a **new empty** database and source directory with writers still stopped. Validate the archive checksum; inspect archive paths; extract with a safe tar implementation. Run `pg_restore --exit-on-error --no-owner --dbname NEW_EMPTY_DATABASE database.dump`. Do not use `--clean` against an existing database. Restore the appropriate application role grants/RLS configuration and configured schema search path.
5. Run `uv run python -m accounting.backup verify --sources /restore/sources --manifest /restore/manifest.json --database /restore/database.dump`. Compare database row counts, source references, posting locks, outstanding jobs, and repair migration versions with the checkpoint. Confirm every required source exists; hash success alone cannot repair sources already missing before backup. Exercise sign-in, a draft download, job recovery and safe posting reconciliation with synthetic accounts.
6. Point the single app instance at the restored database and persistent sources. Confirm readiness and operator status; resume mutations with an audited `operator resume` command. Restore/re-enroll the relevant bridge credentials for the same Windows user and preserve SQLite journals. Do not resend uncertain batches.
7. Record an off-host restore rehearsal, recovery time and source/hash verification as a release acceptance result. A locally created archive alone is insufficient.

## Operator recovery

`uv run python -m accounting.operator status` gives worker/duty state, job counts, cleanup backlog and bounded dead-letter IDs. Use `retry-billing --kind webhook|checkout|change|mail --reference ID --actor OPERATOR --reason 'Verified cause has been corrected'` only after investigating the cause. The retry resets the bounded retry budget and records an audit event; payment binding/idempotency guards still apply.

Alerts are queued through configured SMTP and deduplicated until the condition changes or recovers. A total database outage prevents an outbox write; the deployment readiness monitor must independently notify operators. Configure that external monitor and verify delivery. Low disk space, stalled jobs, dead letters and retention backlog remain visible after service recovery. Crash-left `.admission-*` files are temporary files, not admitted evidence; inspect them during stopped-writer maintenance before removing aged leftovers.

For an uncertain posting:

1. Preserve the frozen server batch and bridge SQLite journal. For a legacy batch with no enrolled bridge, an operator may use `assign-legacy-bridge --reference TOKEN --bridge UUID --actor OPERATOR --reason 'Recover legacy pending batch'` with an active same-firm bridge. This does not dispatch vouchers.
2. On the bridge host, stop new Tally activity and wait for the active import to finish. From the bridge's Python operator environment run `python reconcile.py TOKEN --output evidence.json --tally-idle-confirmed`. The cross-process guard rejects an active bridge dispatch. The command invalidates the old dispatch, exports vouchers and records a quiescence receipt. It never imports vouchers.
3. Verify the selected Tally company and that the export covers **every frozen voucher date**. `complete_export` is false by default. Set it true only after verifying coverage and Tally idleness. An empty export during an active or uncertain Tally request cannot release rows. Retain the original snapshot and the operator's supporting evidence securely.
4. On the application host run `uv run python -m accounting.operator reconcile --evidence evidence.json --actor OPERATOR --reason 'Verified vouchers and complete period export'`. Exact matching remote IDs and financial signatures are reconciled individually. Ambiguous or contradictory entries remain locked.
5. Run `python reconcile.py TOKEN --apply-server-receipt` on the bridge host. Only server-recorded proven-unsent entries are released from the local journal; the old cloud dispatch remains invalidated. Re-review/re-prepare released entries as a new batch. There is no general unlock button or automatic voucher resend.

## External acceptance still required

Record environment/version, synthetic fixtures, expected outcome, observed evidence, owner and date for each item. An unexecuted scenario is **open**, not passed.

| Gate | Required result | Status |
|---|---|---|
| SMTP / identity | Delivery and expiry of signup/reset/invite mail; resend/revoke; no secrets in logs; bounded sender under failure; alert deduplication and recovery | Open — no real SMTP used |
| Windows bridge / disposable Tally | Packaged launch, user-scoped credential protection, enrollment/revocation, hostile origin, company/account binding, disconnect before/after dispatch, partial import, bridge restart, missing journal, lost cloud acknowledgment, operator quiescence and individual reconciliation | Open — mocked bridge tests only |
| Existing Tally masters | Automatic creation adds only missing ledgers; existing opening balances and bill-wise settings unchanged | Open — inspect a disposable company before/after |
| Supported browsers | Enrollment/local-network permissions; password and Google signup/link/recovery; invite paste; logout/account switch; uploads, password PDFs, reload recovery, explicit paid retry/cancel, review/date edits, original downloads, pagination conflict and posting-status polling | Open — automated utility tests and builds only |
| Razorpay sandbox | Purchase, renewal, add-on, refund, dispute, duplicate and late events; exhausted retry recovery | Open — checkout remains disabled |
| Deployment / restore | Intended database role/RLS, one-instance enforcement, restart recovery, disk/database outage, readiness/alerts, coordinated off-host backup restore and hash verification | Local restore passed; off-host/deployment gates open |
| Capacity / extraction | Representative maximum-size inputs and supported layouts, concurrent users, reverse-proxy limits, disk exhaustion, query/payload budgets and recovery behavior | Synthetic local measurements only; production-sized acceptance open |

## Final verification record

- Full root suite: 1,108 passed, one skipped; no failures. The skip is the existing optional agent-lab case. Two multiprocessing/fork deprecation warnings remain in diagnostic tests.
- Additional bridge, recovery/operations and Dashboard suites: **40 passed**. The Dashboard subset includes all 12 backend tests. FastAPI TestClient emits its existing httpx deprecation warning.
- Frontend: all 52 tests, lint and build passed. Dashboard frontend: all three tests, lint and build passed.
- Ruff and bridge Python compilation passed. Diff whitespace was checked with CRLF recognition, preserving the Windows bridge files' original line endings.
- Final local restore: 10,006 statements, 10,100 transactions, the held maximum-size import, five source files with matching hashes, and migration versions 001–006. The source archive and restored disposable database were verified without production credentials.
- Identity concurrency follow-through: **82 passed** in 68.10 seconds, including verification/resend lock ordering, Google linking, canonical registration, invitation consumption, restricted recovery and session revocation. The final tree collects 1,114 root tests; the five additions after the full run are covered by the focused runs above.

No deployment, live provider call, production database mutation, real Tally operation or checkout enablement was performed. Existing workspace changes were preserved. The external gates above remain open.
