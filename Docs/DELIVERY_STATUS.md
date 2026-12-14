# Accounting workspace delivery status — 7 September 2026

Current launch scope is bank statement processing, review, export and Tally posting. Broader feature descriptions below are historical.

## Latest implementation audit — 8 September 2026

[IMPLEMENTATION_AUDIT.md](IMPLEMENTATION_AUDIT.md) records the hybrid UI, restored
serial numbers, atomic manual entries, durable bank posting, paginated invoices,
reconciliation layouts and additional authorization/billing fixes. Final checks
pass: **156 Python tests, 23 individual JavaScript tests, Ruff, frontend lint and
production build**. Counts below are historical. Provider integrations,
production infrastructure and live acceptance remain open; the audit separates
these from completed work and measured improvements.

## Quality follow-up — 8 September 2026

The current competitor matrix, page acceptance criteria, remaining work and owner
setup requirements are in [QUALITY_RELEASE_PLAN.md](QUALITY_RELEASE_PLAN.md).
This follow-up adds source-linked invoice comparison, fuller workpaper exports,
verified portal-to-books drafts, optional-date and statement-search fixes,
revocable sessions, protected password changes, shared authentication throttling
and atomic team-access changes with last-admin protection. Page alignment,
statement filters/date ranges and the Tally company context were refined.

The final backend regression run passes 62 tests against disposable PostgreSQL;
Ruff and the frontend lint/test/build checks pass. New additive migrations add
`users.session_version` and `auth_request_limits`. Stage these before release.
Set `APP_ENV=production` and a random signing secret of at least 32 characters;
the Render blueprint now sets production mode. Short access tokens default to
900 seconds, with current account checks on both access and refresh requests.

The broader integration and live acceptance requirements below remain open.
No provider account, production database, payment or live Tally company was used.

## Optimization follow-up

See [CODE_QUALITY_PLAN.md](CODE_QUALITY_PLAN.md) for the subsequent code-quality
pass: lazy routes, indexed anomaly/ledger matching, unused-code and dependency
removal, smaller list responses, and a build-size budget. Latest regression count:
50 Python tests and 9 JavaScript tests pass. Both runtime dependency audits report
no known vulnerabilities. The subsequent [UI pass](UI_DELIVERY.md) resolved the React prop-contract lint
debt. Larger refactors remain documented in the code-quality plan. The feature delivery record below describes
the earlier implementation pass.

## Implemented

- Bank CSV/XLSX/XLS extraction, strict money/date parsing, row-level error messages and statement arithmetic validation.
- Unique bank upload storage names, 25 MB upload limits and purchase company-ownership checks.
- Corrected bank voucher debit/credit signs to follow Tally's documented Payment XML. Existing live vouchers were not modified.
- Bank posting selects only explicitly verified, unposted rows; posting no longer verifies every row automatically. Filtered posting marks only explicitly posted transaction IDs as synced.
- New purchase, sales, credit-note and debit-note workspace: upload, manual entry, editable tax/item detail, drafts, verification, export and bulk posting.
- Invoice PDF/image extraction using the configured Gemini account, with a bounded request timeout and structured output. Values require human verification.
- B2B GST JSON import for GSTR-1/2A/2B and multi-sheet spreadsheet import. Unsupported GST sections are rejected explicitly, not silently discarded.
- Saved party mappings, GSTIN/name-based ledger suggestions, single-account suggestions, tax ledger suggestions and explanation text. No measured AI accuracy claim.
- Separate party, purchase/sales and tax entries; item allocations and optional new bill references; exact Tally company binding and stable remote identifiers.
- Per-document optimistic edit revisions, database posting reservations, audit events and source attachment retention/download.
- Local bridge posting journal, serialized duplicate prevention, explicit acceptance counts, partial/empty-response rejection, safe recovery of cached acceptance without resending. Definite connection failures release unsent reservations; timeouts stay locked.
- GST reconciliation with company/date scope, tolerance, missing/mismatched/ambiguous results and downloadable workpapers.
- Bank-to-books candidate matching for one selected bank statement and an explicitly selected Tally bank ledger. Same-day identical amounts are flagged ambiguous; matches still need reference review.
- Ledger/stock item/unit creation and editing, with an explicit target company and opening balance preservation when left blank.
- Legacy purchase history retained; unposted rows can migrate into the validated workspace. Old unsafe purchase posting UI has been replaced.
- Dashboard includes new sales/purchase document counts.
- Removed unused `xlsx`; updated compatible dependencies, Vite to 6.4.3 and React Router DOM to 7.18.3. The final npm install audit reports zero vulnerabilities.

## Verification

- 45 Python tests pass, including actual disposable PostgreSQL tests for the existing schema plus new migrations, source retention, tenant isolation, stale edits, posting races, audit events and the filtered bank-sync regression.
- 6 JavaScript tests pass for master XML escaping/alteration and bank accounting signs.
- Frontend production build passes on Vite 6.4.3. Newly added/rewritten workspace components pass targeted ESLint checks.
- Browser inspection with synthetic fixtures confirmed company selection, invoice review, verification and the posting-button transition. This was UI verification, not a live financial posting.
- No migration or write was performed against the user's configured database or live Tally company.

## Still required before calling the entire competitor feature set complete

1. **GST/IMS filing integration:** select an authorized GST/GSP provider, obtain its current API/schema documentation and sandbox access, implement taxpayer authorization and filing acknowledgments, and verify against the sandbox. Current reconciliation/export is a workpaper, not a filed return or ITC-eligibility determination.
2. **Direct Vyapar integration:** supported API documentation/access is required. Generic CSV imports are available; direct synchronization is not implemented.
3. **WhatsApp collection/reminders:** requires a selected business messaging provider, business account configuration, approved templates and recipient consent. Not implemented.
4. **Live Tally acceptance:** validate invoices with the intended Tally version, existing tax ledgers, GST configuration, stock units, batches, company period and actual export/import fixtures. Generated XML tests do not establish complete GST-reporting compatibility.
5. **Live OCR benchmark:** test representative anonymized invoices through the configured model, measure corrections and cost. Real provider extraction was not called during this change.
6. **Wider accounting coverage:** non-B2B GST JSON sections, amendments, export/SEZ/RCM-specific treatments, direct editing of already-posted vouchers and fully automated return preparation/filing remain outside the implemented paths. Use explicit rejection/manual workpapers rather than infer support.
7. **Commercial rollout:** invoice-specific metering/plan packaging, provider error recovery and production load/retention monitoring need product decisions and acceptance testing. Existing subscription checkout remains in place.

## Operational notes

- Run `uv sync --locked` for the backend and rebuild/reinstall the Windows bridge so the new `posting_journal.py` module is included.
- Startup applies additive document/source/event tables after the existing schema initialization. Back up and stage database changes before production deployment.
- Invoice uploads are capped at 25 MB; spreadsheets at 100,000 rows and 500 columns per sheet. Current document listing caps at 10,000 documents per requested range; bank comparison caps at 50,000 source rows.
- Original invoice attachments are retained in PostgreSQL `accounting_sources` and referenced by document records. Include them in backups; migrate to object storage when volume warrants it.
- Set `INVOICE_GEMINI_MODEL` to a PDF/image-capable model, or use the existing `GEMINI_MODEL`; `GOOGLE_API_KEY` is required for invoice reading.
- The bridge journal defaults to `%LOCALAPPDATA%/PVS-Tally-Bridge/posting.sqlite3` on Windows, or `~/.local/share/PVS-Tally-Bridge/posting.sqlite3` elsewhere. `TALLY_POSTING_JOURNAL` overrides the path. Preserve the journal across bridge upgrades; do not delete it to bypass uncertain outcomes.
- Unknown/partially posted results remain locked for inspection. The recovery action only retrieves recorded acceptance; it does not claim to resolve an unknown Tally write.
- Bank vouchers posted by the prior reversed-sign builder may need accountant review in Tally. This release corrects new posting behavior and does not alter previous books.

## Reference used for accounting signs

[Tally's official Payment XML example](https://help.tallysolutions.com/article/DeveloperReference/integration-capabilities/case_study_1.htm/) debits the expense with a negative amount and credits the bank with a positive amount. [Tally's sample XML](https://help.tallysolutions.com/sample-xml/) documents inventory and accounting allocations.
