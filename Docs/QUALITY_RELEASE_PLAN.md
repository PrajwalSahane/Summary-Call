# GodValley quality and release plan — 8 September 2026

GodValley should make an accountant's daily work clear, fast and dependable.
Keep useful accounting controls visible, group advanced fields, and require
verification before posting. A local build passing tests is not evidence of
complete competitor parity or production acceptance.

## Competitor evidence and actual gaps

Checked the vendors' own public pages on 8 September 2026. These describe
advertised capabilities; their accuracy, performance and security claims have
not been independently verified.

| Workflow | Public competitor evidence | GodValley status | Acceptance still needed |
| --- | --- | --- | --- |
| Bank extraction and ledger assignment | [TaxOne data entry](https://taxone.vyapar.com/data-entry-automation-feature), [Vouchrit](https://www.vouchrit.com/) | PDF pipeline, spreadsheet imports, review, saved mappings, candidate suggestions and verified posting exist | Benchmark representative banks, scanned files, correction rate and cost |
| Purchase/sales entry, inventory allocations | Same sources advertise invoice/spreadsheet entry and Tally posting; Vouchrit also advertises stock predictions | Purchase, sales and note workspaces, editable items, tax accounts and drafts exist | Actual Tally acceptance for supported GST, stock, unit and bill-reference configurations |
| GST comparison | [TaxOne GST reconciliation](https://taxone.vyapar.com/gst-reconciliation-feature) | B2B GSTR-1/2A/2B imports, mismatch/missing/duplicate categories, side-by-side values, source links and CSV workpapers | Wider GST sections and amendment-specific workflows; accountant-approved fixtures |
| GST source to books | TaxOne advertises preparing books from portal data | Verified portal record can create a separate books draft, with source/history retained and duplicate protection | Pilot with real anonymized portal exports and invoices |
| GST/IMS filing and ITC workflows | TaxOne advertises direct GST workflows | Local reconciliation is available; filing, IMS actions and eligibility determinations are not implemented | Authorized provider, taxpayer authorization, current schemas, sandbox acknowledgments and error/retry handling |
| Direct Vyapar synchronization | TaxOne advertises Vyapar connectivity | File imports available; direct synchronization is not implemented | Supported partner/API access and sync/conflict semantics |
| WhatsApp collection and practice management | [TaxOne homepage](https://taxone.vyapar.com/) currently labels both “Coming Soon” | Not implemented | Product scope and business messaging provider; do not treat roadmap marketing as verified released parity |

## Changes in this quality pass

- Standardized page-heading alignment and spacing across the workspace. Statement
  filters sit above the table; pagination stays outside horizontal table scrolling.
  Date ranges show complete From/To values. Statement search also finds filenames.
- Companies & masters now has an explicit company selector, an offline cache
  explanation, four frequent master tabs and a menu for additional types.
- Added invoice comparison with highlighted differences and links to each source.
  Workpaper export includes party, date, document IDs, taxable values, taxes and
  totals from both books and portal records.
- Added verified portal-to-books draft creation. It preserves source evidence,
  records both sides of the audit link and never marks the copy verified or posted.
- Fixed empty invoice results when optional date filters were blank. The server
  also rejects reversed date ranges. Browser testing against the actual API found
  this bug; a mocked preview had not exercised it.
- Added a separate Security settings section, current-password verification,
  password confirmation, bounded validation and session renewal after a change.
  Preserved profile names for existing stored sign-in responses.
- Access and refresh requests check the current account's active state and session
  version. Suspending access, changing roles or changing a password revokes old
  sessions. Removed implicit assignment of unassigned accounts to a firm's data.
- Added shared PostgreSQL authentication rate limits, production signing-secret
  checks, required JWT claims and security response headers. Access tokens default
  to 15 minutes; refresh tokens default to 30 days.
- Team updates validate input before writes, update role/status atomically, and
  serialize changes by firm so concurrent updates cannot remove the last active
  admin. Self-suspension, self-deletion and self-demotion are rejected.
- Removed unused Vite starter CSS after checking imports. Reused existing
  libraries, native dialogs and standard ASGI/PostgreSQL primitives. No runtime
  dependency was added for these features.
- Removed the duplicate ledger form/XML builder. The shared master editor retains
  company context and optional state, and owns creation/alteration validation.

## Page acceptance plan

| Screen | Required local behavior | External/pilot acceptance |
| --- | --- | --- |
| Sign-in, profile, security | Clear errors, current account checks, preserved names, revoked-token rejection | Google OAuth configuration; account recovery and session-management policy |
| Overview | Actual counts, working review links, loading/error states, no invented metrics | Production volume and latency |
| Bank statements | Filename search, complete dates, upload limits, pagination and visible errors | Representative bank/OCR samples and storage retention |
| Statement review | Explicit verification, account assignment, original evidence and safe posting selection | Windows/Tally acceptance and interrupted posting recovery |
| Purchases, sales, credit/debit notes | Imports, edits, duplicate checks, revision conflicts, verification and source history | Broader accounting/GST treatments and real extraction quality |
| GST reconciliation | Date/company scoping, differences, drill-down, workpapers, separate books draft | Provider-backed filing/IMS and wider GST sections |
| Bank reconciliation | Explicit bank ledger/period, ambiguous candidates and export | Real Tally voucher datasets and accountant review |
| Companies and masters | Visible target company, offline records, clear bridge failures | Supported Tally version, master types and alteration behavior |
| Team | Firm isolation, access revocation, validated updates and last-admin protection | Firm onboarding and seat-limit concurrency under load |
| Billing | Real plan/usage values, failure states, restricted management actions | Payment sandbox, signed webhook/replay tests, invoice metering and plan decisions |
| All screens | Readable defaults, keyboard access, aligned headers, responsive containers and consistent themes | Actual-device/browser matrix and accessibility review with users |

## Release sequence and completion criteria

1. **Local regression baseline:** run all locked-dependency checks, real API UI
   flows and responsive inspection. Maintain generated demo fixtures. Do not
   remove source retention, revisions or posting reservations to reduce code.
2. **Accountant pilot:** obtain anonymized bank, invoice, note and GST files plus
   expected results. Add support only with fixtures and explicit accounting rules.
   Measure extraction corrections and cost per document. Agree supported formats.
3. **Tally acceptance:** rebuild the bridge and use a disposable company. Compare
   resulting vouchers, GST reports, stock and balances with expected outputs.
   Exercise duplicate clicks, connection loss, partial acceptance and recovery.
4. **Provider integrations:** implement one provider contract at a time after
   sandbox access is available. Include authorization, tenant ownership, durable
   job/result records, retry limits, revocation, webhook authentication and visible
   recovery. Provider setup alone does not finish the implementation.
5. **SaaS launch:** choose hosting/storage budget, durable bank-file storage,
   backups and restore exercises, monitoring, email/support and retention policy.
   Stage additive migrations and test rollback/recovery. Run independent security,
   accessibility and load reviews before describing the whole service as ready.

Security work still includes a decision and implementation for account recovery,
email verification, MFA, refresh-token rotation/session inventory and browser-token
storage. The current CSP limits framing/objects/base URLs; it is not a complete
script-source policy or an XSS guarantee. Configure trusted reverse-proxy client
addresses before relying on per-IP limits. Rate limits complement, rather than
replace, infrastructure protection. Bank files currently need durable deployment
storage; the existing free Render blueprint does not supply a persistent disk.

## What is needed from the owner

No secrets should be pasted into chat. Provider names, documentation links and
anonymized files are sufficient for planning; credentials belong in local secrets
or the deployment platform's secret settings.

1. **GST/IMS:** chosen authorized API provider, sandbox documentation, test taxpayer
   authorization and desired initial return/IMS operations.
2. **WhatsApp:** Meta business/provider account, business phone number, approved
   templates, recipient opt-in process and collection/reminder scope.
3. **Vyapar:** supported API or partner documentation and a test account/dataset.
4. **Tally:** exact version, Windows test machine, disposable company, tax ledgers,
   stock units and expected sample vouchers/reports.
5. **Extraction pilot:** anonymized invoices, bank statements, credit/debit notes,
   GST exports and expected corrections; model access configured locally.
6. **Launch:** hosting/storage budget and account, DNS access for godvalley.ai,
   sender/support email, backup target, payment sandbox and pricing/metering choices.

Start with the sample files and disposable Tally company. They validate the core
product before paying for wider integrations.

## Reproducible verification

Run `uv sync --locked`, `uv run ruff check .`, and `uv run pytest`. Set
`ACCOUNTING_TEST_DATABASE_URL` explicitly to include PostgreSQL tests; they create
and remove private test schemas. Without it, those tests skip visibly.

In Frontend, use Node 24 LTS and run `npm ci`, `npm run lint`, `npm test`, and
`npm run build`. `scripts/check-bundle.mjs` enforces the startup-size budget.

For browser checks, build the frontend, set that disposable database URL, and run
`uv run python scripts/ui_demo.py`. It serves the real API/build on loopback port
5176, ignores `.env`, generates a temporary signing secret and demo records, and
removes its schema/uploads on clean shutdown. Sign in with the printed demo
credentials. Use only synthetic files; keep the bridge disconnected and avoid
external provider actions. This script is for local QA, never deployment.

Latest evidence: 62 backend tests pass, including the final team-concurrency and
filename-search additions; verification details are recorded in UI_DELIVERY.md.
The real API browser flow exercised sign-in, GST mismatch comparison, source
drill-down, books draft creation, audit history, rejected totals and corrected
verification. No live Tally posting or provider filing was performed.

## Authentication and billing regression follow-up — 8 September 2026

The signed-webhook tests now exercise the locked Stripe SDK rather than a mock
event object. They caught and fixed the Stripe 15 dictionary-conversion failure,
unpaid Checkout fulfillment and ignored delayed-payment success. Razorpay add-on
fulfillment uses the server-created order, validates payment/order IDs, captured
status, INR currency and the full configured amount, and retains database payment
ID deduplication. Eight concurrent duplicate inserts grant one add-on. Catalogue
availability and checkout now require provider credentials, product configuration
and a webhook signing secret. Blocking checkout SDK calls use the existing
Starlette thread pool; Razorpay requests have bounded connect/read timeouts.

Google sign-in now requires an explicit verified-email claim and the correct
linked subject. Linking an existing password account by email requires a Google
hosted address; other addresses keep password sign-in pending a verified linking
flow. Conditional links fail when another link wins the race. Team registration
checks and inserts under the firm lock: eight simultaneous joins to one remaining
seat admit one user. Mapping create/update requests share trimmed, nonempty,
bounded-name validation. The 31 new regression cases and ten existing auth/security
tests pass against synthetic provider payloads and disposable PostgreSQL.

Before enabling paid checkout, configure and sandbox-test Stripe
`checkout.session.completed`, `checkout.session.async_payment_succeeded` and
`customer.subscription.created/updated/deleted`; Razorpay `payment.captured` or
`order.paid` plus the supported subscription status events. Check provider
configuration against [Stripe fulfillment](https://docs.stripe.com/checkout/fulfillment),
[Razorpay order events](https://razorpay.com/docs/webhooks/orders/) and
[subscription events](https://razorpay.com/docs/webhooks/subscriptions/).
Google linking follows the provider's
[subject and email-authority guidance](https://developers.google.com/identity/gsi/web/reference/html-reference).

This does not establish production billing acceptance. A durable provider-event
inbox, event-order reconciliation, refunds, paid-through cancellation semantics,
historical price handling and provider sandbox acceptance remain release gates.
No live charge, real provider request or production credential was used. Synthetic
six-call tests with 20 ms SDK stubs measured 125.96 ms before offloading and 25.75 ms
after; an unrelated event-loop probe improved from 125.93 ms to 9.56 ms. These are
local scheduling measurements, not provider latency or production capacity.

The route audit additionally closed anonymous reads of statements and dashboard
data. Tally status/report/disconnect now use an additive `firm_tally_config` table
with the authenticated firm as the key. Legacy singleton telemetry stays retained
and is neither exposed nor copied into firms. Stage this additive table before
serving the updated API. Restart tests also prove that startup preserves existing
roles and unassigned company history: the obsolete first-user admin promotion and
demo-code deletion no longer run. Tests exercise anonymous, invalid-token,
unassigned-account and cross-firm boundaries, plus independent telemetry updates.

Manual bank entries now accept submitted values atomically, with optional UUID
request keys. The new UI can keep an unsaved draft locally; a cancelled draft does
not need a database row. Successful creation records an audit event, remains
pending and requires a balance recheck before verification. Repeating the same
request key returns the existing row, while changing its original values or
position is rejected. Stage additive `transactions.manual_request_key` and
`manual_request_fingerprint` columns and their per-statement unique index.
Eight concurrent retries produce one row and one creation event in the disposable
database regression. The omitted-values legacy blank-row API remains compatible.

Bank posting reservations prevent accidental concurrent or repeated submission,
but the cloud API still receives bridge-result diagnostics through the authenticated
browser. Cryptographically authenticated bridge receipts remain a production
trust-boundary requirement; local reservation tests do not establish that assurance.
