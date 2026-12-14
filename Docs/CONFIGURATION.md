# Configuration ownership

Application defaults are in `config.toml`. Python validates them with the existing
Pydantic dependency in `settings.py`; TOML parsing uses the standard library.
There is no new dependency or settings framework.

| Where | What belongs here | Examples |
| --- | --- | --- |
| Root `.env` locally; host secret/environment settings in production | Secrets and deployment identity | `APP_SECRET_KEY`, database credentials, Google/Mistral/OpenRouter keys, Razorpay secrets |
| Root `.env` / deployment environment | Addresses, provider identifiers, environment mode | `APP_ENV`, `DOCS_DIR`, `CORS_ALLOW_ORIGINS`, `GOOGLE_CLIENT_ID`, `GEMINI_MODEL`, `OPENROUTER_MODEL`, Razorpay plan IDs |
| `config.toml` | Reviewed, non-secret operational defaults | Token lifetimes, DB pool bounds, extraction batching, OCR selection, processing budgets, rollout switches |
| `Frontend/.env` / frontend build environment | Public values compiled into browser code | `VITE_GOOGLE_CLIENT_ID`, optional `VITE_STATEMENT_POLL_MAX_MS` |
| `Frontend/src/config.js` | Public frontend defaults and parsing | Shared Google client ID and polling duration |
| PostgreSQL migrations and billing tables | Product policy, payment evidence, customer state | Prices, verified billing periods, grants, consumed usage, memberships |
| Tally bridge settings on the user's PC | Local connection details and journal path | Bridge token, Tally URL, active company, posting SQLite journal |

Never put a secret in a `VITE_*` variable: it is downloadable by the browser.
The Google client ID is public; this application's Google token verification does
not use `GOOGLE_CLIENT_SECRET`. Razorpay's webhook secret and signing key remain
backend-only. `.env` files are ignored; `.env.example` files are committed.

## Precedence and validation

1. Process environment variables override the root `.env` (dotenv never overwrites them).
2. The root `.env` is resolved relative to `settings.py`, independent of the launch directory.
3. Environment values override matching `config.toml` defaults.
4. Environment-only fields use their model defaults when absent. Blank values use
   defaults, except `DATABASE_PASSWORD`, whose literal content is preserved.

`config.toml` accepts only the listed sections and operational keys. Unknown keys,
duplicate keys across sections, and secrets in that file fail validation. Invalid
booleans, negative/zero budgets, invalid batch bounds and reversed pool sizes fail
instead of silently changing behavior. Errors report key names, not input values.
Settings instances are immutable and reused while the environment is unchanged.
Restart the service after changing either file; startup-bound clients and CORS
configuration are intentionally not live-reloaded.

Existing names (`GEMINI_BATCH_SIZE`, `DB_POOL_MAX`, `BILLING_FREE_PAGES`, etc.) still
work as environment overrides. `PDF_TEXT_EXTRACTION` preserves the previous aliases
`odl`/`opendataloader`, `ocr`/`api`, and `smart`/`detect`/`mixed`/`default`.

## Backend deployment keys

- **Runtime/security:** `APP_ENV` (`development`, `test`, `production`), `APP_SECRET_KEY`,
  `CORS_ALLOW_ORIGINS`, `PORT`. `RENDER=true` also activates production safeguards.
  Production rejects missing/short signing secrets and wildcard CORS.
- **Database:** use `DATABASE_URL`, or `DATABASE_HOST`, `DATABASE_USER`,
  `DATABASE_PASSWORD`, `DATABASE_NAME`, `DATABASE_PORT`. Complete discrete settings
  take precedence for compatibility; do not configure both styles. URLs use the
  standard parser and support IPv6 and encoded credentials/database names.
  `DATABASE_SSL=0` explicitly disables TLS. Otherwise URL `sslmode` is respected;
  without it, loopback connections are local and remote connections require TLS.
  `require` encrypts; use `verify-full` with a trusted CA for certificate and hostname
  verification. Non-SSL remote deployments must deliberately opt out.
  The application pool starts with **one connection and allows five per process**;
  additional database work waits for a free connection. Budget the sum of every
  API worker, local server, hosted instance and operator tool below the provider's
  shared limit. The previous maximum of 20 exceeded this deployment's 15-session
  Supabase limit on port 5432. Restart existing servers after changing pool settings;
  environment overrides of `DB_POOL_MIN` and `DB_POOL_MAX` still take precedence.
  Startup failures and shutdown both close the application pool. See
  [Supabase's connection-limit guidance](https://github.com/orgs/supabase/discussions/22305).
- **AI:** `BANK_AI_PROVIDER=openrouter` is the default and uses `OPENROUTER_API_KEY`
  and `OPENROUTER_MODEL`. The optional `gemini` selection keeps Google AI Studio
  available as a backup using `GOOGLE_API_KEY` and `GEMINI_MODEL`.
  Either provider's OCR path also requires `MISTRAL_API_KEY`
  when OCR is selected. CSV/Excel imports and startup do not require a model client.
  Models must support the selected provider's input and structured output settings;
  configured model identifiers alone do not verify provider availability.
- **Sign-in:** `GOOGLE_CLIENT_ID`, matching frontend `VITE_GOOGLE_CLIENT_ID`.
  Google Identity Services checks the JavaScript origin (`https://godvalley.ai`), not a path.
- **Path prefix:** `APP_BASE_PATH` (default empty). `/v1` serves the SPA at `/v1/` and every
  API route at `/v1/api/...`, including the Razorpay webhook
  `/v1/api/billing/webhooks/razorpay`. The refresh cookie path becomes `/v1/api/auth`.
  `APP_PUBLIC_URL` stays the origin without a path (`https://godvalley.ai`); mail and
  invite links append the prefix. The image must be built with the same `VITE_BASE_PATH`.
  `/api/ready` and `/api/health` also answer inside the container. Interactive docs stay
  off in production. See [deploy/README.md](../deploy/README.md).
- **Client address:** `TRUSTED_PROXY_CIDRS` (default `172.16.0.0/12,10.0.0.0/8,127.0.0.1/32`),
  `TRUSTED_PROXY_HOPS` (default 0), `TRUST_CF_CONNECTING_IP` (default false). Login and
  recovery limits use this address. Forwarded headers from any other peer are ignored.
  The godvalley deployment sets hops to 1 and trusts `CF-Connecting-IP`. See
  [deploy/README.md](../deploy/README.md).
- **Payments:** `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`,
  `RAZORPAY_PLAN_ID_PLUS`, `RAZORPAY_PLAN_ID_PRO`, `RAZORPAY_PLAN_ID_MAX`. Credentials
  do not enable checkout; `BILLING_CHECKOUT_ENABLED` remains false by default.
- **Evidence:** `DOCS_DIR`. Keep source files on private, persistent storage and back
  them up together with the database. Development retains the repository `Docs`
  default for old source links. Production requires an absolute, writable path
  outside that directory, such as `/var/data/bank-evidence`; it must be on a real
  persistent volume. The Render blueprint now declares a paid Starter service
  and disk, which have not been provisioned. Before relocating
  existing evidence, copy and verify it, switch the path, verify old statement PDFs,
  and retain the previous copy until restore testing succeeds.
- **Local entitlement testing:** `BILLING_TEST_FIRM_NAME`, `BILLING_TEST_UNTIL`.
  Existing strict development-only checks and timezone-aware expiration are retained.
  Requires an explicit `APP_ENV=development`; an unset mode grants no testing override.

Plan amounts and allowances must **not** move into `.env`: changing them there
would evade the versioned catalogue and payment validation. Operational budgets
in `config.toml` are separate from purchased business units, including Max.

## OpenRouter extraction

Keep credentials and model identifiers in the ignored backend `.env`:

```dotenv
OPENROUTER_API_KEY=<your backend-only key>
OPENROUTER_MODEL=google/gemma-4-31b-it
BANK_AI_PROVIDER=openrouter
```

The adapter reuses the statement prompts, Decimal validation, page ownership and
accounting pipeline. It renders bounded page images locally with the existing
PyMuPDF dependency; it does not enable a provider PDF/OCR plugin. Gemini retains
its native PDF implementation. Existing `GEMINI_BATCH_SIZE`,
`GEMINI_BATCH_CONCURRENCY` and `GEMINI_ORDERED_BATCHES` names control batching for
both providers for compatibility. OpenRouter requests omit `max_tokens` and
`max_completion_tokens` for both transactions and summaries. The former
`OPENROUTER_MAX_OUTPUT_TOKENS` setting has been removed; old environment overrides
have no effect. The selected provider applies its own default and model/context
limits, as described in [OpenRouter's parameter documentation](https://openrouter.ai/docs/api_reference/parameters).
Startup request logs show `output_token_limit=provider_default`. Truncated
responses still fail instead of committing partial results.
`OPENROUTER_REQUEST_TIMEOUT_SECONDS` defaults to 600 (allowed range 30–600),
replacing the hard-coded 120-second deadline. This bounds each complete request;
HTTP connection establishment is limited to 30 seconds, and the durable job still
has a 30-minute deadline. Raising the deadline allows slower responses but does
not guarantee provider availability.

The free Gemma endpoint uses its supported JSON mode with the shared schema in
the prompt. Returned data still passes the backend's Pydantic/Decimal validation;
missing transaction arrays, invalid amounts and incomplete responses fail closed.
Other configured models retain provider-enforced JSON schema requests.

All application requests deny provider data collection and disable hidden provider
fallbacks. Eligible providers are ordered by throughput so larger extraction
responses prefer faster generation, while retaining the existing price ceilings
and privacy requirements. This preference does not guarantee response time.
Models ending in `:free` have all routing price ceilings set to zero,
preventing paid model routing. Existing Mistral OCR remains a separate service
when selected. The paid variant `google/gemma-4-31b-it` has token price ceilings of
$1/million input and $2/million output, with no separate image or request fee.
Those paid ceilings are **not a total spending limit**; use an OpenRouter key
credit limit for a total budget. If no compatible provider is available, extraction
fails closed. Free availability and extraction quality remain unverified live.

OpenRouter retries explicit HTTP 429/503 responses up to **three times after the
initial attempt** (four attempts total), including free models, as requested for
testing. Connection-establishment errors (`ConnectError`/`ConnectTimeout`, before
response headers) share that same three-retry budget. Requests interrupted during
upload or response reading are not automatically resent. Backoff is 5, 10 and
20 seconds, or the provider's longer `Retry-After`
value (numeric seconds or an HTTP date). A requested wait above 60 seconds returns
an error for a later manual retry instead of retrying early. Retry logs include
status, attempt count, delay and stage, without provider response bodies.

Failed free attempts still consume the provider's daily allowance. Both providers
use the configured concurrency, including free models: five concurrent requests
per statement by default. The summary and transaction requests share those five
slots. Provider HTTP 429 failures are reported; concurrency is not silently reduced.
This is not an account-wide RPM guarantee across jobs/processes.
Other HTTP errors, invalid/truncated responses and uncertain transport failures
after connection establishment are not resubmitted. There is no
automatic Gemini fallback: set `BANK_AI_PROVIDER=gemini` and restart to restore
it. Existing uncertain jobs still require the usual reconciliation/recovery.
Background failures log the job ID, exception type and, for the OpenRouter adapter,
its public-safe reason (such as HTTP 429). Arbitrary exception messages and provider
response bodies remain excluded from logs.

`uv run python scripts/trial_openrouter.py` runs a separate, zero-priced manual
trial with generated statement pages only. It never opens uploaded financial
documents or connects to the application database. It uses the same free-model
JSON mode, zero-price routing and denied data collection as the application. See
[the trial report](OPENROUTER_TRIALS.md) for actual results and remaining checks.

## Troubleshooting statement processing

An upload rejected with HTTP 429 and `processing_limit_exceeded` has not started
OCR/AI. Its message identifies `concurrency`, `daily_attempts`, `daily_pages`, or
`pending_storage`, with structured `used`, `limit`, and `requested` counters.
`processing_admission_denied` logs those counters and firm/company IDs without
document content. Max, including the local testing override, still has these
operational limits; its unlimited transaction allowance is separate.

Concurrent slots cover whole uploads, independently of parallel LLM batch calls.
An interrupted request holds its slot for five minutes; a job left behind by a
crashed process holds it until its existing 30-minute lease expires. A concurrency
response includes a suggested recheck time from the earliest lease expiry; a job
can finish sooner, and a later interruption can introduce a cooldown. Daily
attempt/page budgets include failed attempts and reset at 00:00 UTC (05:30 IST).
Daily denials use that reset for `Retry-After`, instead of the old fixed five
minutes. Storage denials have no guessed retry time: processing must finish or
held results must be released/expire. An upload larger than the entire daily page
budget needs splitting, so it also has no automatic retry time. Denied admissions
do not create jobs or consume attempts, pages, or accounting units.
Admission diagnostics were verified with 293 backend tests on disposable
PostgreSQL and mocked providers, plus frontend lint, 31 tests, and the production
build. Ruff passed. Coverage includes competing admissions, failed-job cooldowns,
UTC reset boundaries, all four operational caps, and error propagation to the UI.

New upload attempts use distinct idempotency keys. A network retry of the same
attempt retains its key, so a lost response cannot start extraction twice. Once
the server confirms failure, the upload row's **Retry** action starts a new
attempt. The previous content-derived key replayed failed jobs indefinitely;
reloading the frontend and re-uploading fixes that legacy loop. Accounting usage
fingerprints and duplicate detection remain independent of request keys.

Failed job status includes `error`, `error_code`, the processing stage, and a job
reference. Provider failures also include the provider and HTTP status. Safe
diagnostics are stored in the existing private job response JSON; no migration is
required. Older failures cannot recover their original exception and explicitly
say that details were not recorded. Held results remain private.

Search backend stderr for `processing_job_failed` and the job reference. Logs
include firm/company IDs, stage, exception type, error code, provider HTTP status,
PostgreSQL SQLSTATE and traceback **locations**. They exclude exception text,
provider bodies, financial inputs, source lines and frame locals. Cleanup or
failure-status write errors are logged separately without masking the original
failure. `processing_failed_job_replayed` identifies an old request being reused.
OpenRouter transport failures retain `provider=openrouter` and a whitelisted
`provider_failure_kind` in job status. Known transport exception names and elapsed
milliseconds are also persisted, so they remain available after terminal output
is lost. The UI distinguishes connection, read,
write, HTTP-pool and whole-request timeouts from other connection failures.
Their logs include the original transport exception type, summary/transaction
phase, source page numbers/count, elapsed milliseconds and request deadline.
No request headers, source text or raw provider messages are recorded. All these
uncertain failures retain the five-minute retry cooldown and are not automatically
resent or switched to Gemini. Old generic timeout records cannot be reconstructed.

Application startup enables INFO logging for `AI.openrouter` without increasing
other SDK/root logging levels. Each LLM call logs `openrouter_request_start`,
`openrouter_response_headers` and `openrouter_complete` or a specific failure.
While waiting for the complete JSON response, incoming keepalive/body chunks
produce `openrouter_waiting` at most once every 15 seconds. These byte counts are
transport activity, not completed transaction counts; silence does not prove a
request stopped. The local request reference links attempts; `generation` matches
the OpenRouter dashboard. Completion logs include the serving provider, row count
and token counts. Headers alone do not mean generation succeeded. Bodies remain
private and are capped at 2 MiB; partial, oversized and invalid results cannot be
committed. Provider errors inside HTTP 200 are reported with their numeric error
code, without automatically resending an accepted request.

Manual paid-provider checks on 13 September 2026 used generated statements only:
the earlier one-page request returned two correct rows in 14.08 seconds through
DeepInfra. A paired five-page/60-row comparison used identical input and existing
price/privacy limits: default routing hit the diagnostic's 240-second deadline;
throughput routing via ModelRun returned all 60 rows with matching page numbers,
dates, narrations, amounts, directions and balances in 77.13 seconds, costing
$0.00864125. The updated application adapter then returned two correct synthetic
rows in 2.96 seconds and emitted start/header/completion logs. These are individual
manual samples, not production latency guarantees. No accounting records were
created. The proposed real HDFC trial was blocked before transmission by automatic
approval review because its upstream destinations differ from the prior approval;
that live check remains unverified pending explicit authorization.
Regression checks for this change: Ruff passed; 284 backend tests passed using
disposable PostgreSQL and mocked providers; frontend lint, all 30 tests and the
production build passed. Startup JavaScript remains 139.28 kB gzip.

Direct Google Gemma 4 uses `GEMINI_BATCH_CONCURRENCY=5` and
`GEMINI_ORDERED_BATCHES=false`, so summary and transaction requests run in parallel.
Transaction requests use `GEMINI_BATCH_SIZE=5`: four new pages plus one overlapping page,
including for Gemma. A 15-page statement uses pages 1–5, 5–9, 9–13 and 13–15;
the final request may contain fewer pages. The separate summary request uses up
to four selected opening/closing pages, within the same five-request concurrency
limit. `GEMINI_REQUEST_TIMEOUT_SECONDS` in `config.toml`
defaults to 300 (allowed range 30–300); the whole job still has a 30-minute deadline.
The previous 120-second request timeout interrupted the live HDFC transaction batch.
Google HTTP 429/503 responses allow two retries, with 5/10-second
minimum delays and Google's longer structured `RetryInfo` delay respected. Delays
over two minutes are deferred to a later manual retry. Other errors and ambiguous
transport failures are not automatically resubmitted. These settings do not
guarantee provider capacity across jobs/processes.
OpenRouter retains its separate three-retry policy described above.

Verification on 12 September 2026: 251 backend tests passed using disposable
PostgreSQL and mocked providers; 30 frontend tests, lint and production build
passed. Startup JavaScript changed from 139.15 to 139.28 kB gzip. A manual direct
Google test extracted all six rows from a generated two-page statement. The
user-approved 15-page HDFC check encountered Google HTTP 429, HTTP 500 and a
120-second timeout. The final two-page-batch run completed its summary but Google
returned HTTP 500 for transaction extraction. A separate JSON-mode compatibility
probe ended with a connection error, so it did not establish a schema problem and
the production response schema remains unchanged. No live HDFC extraction was
completed, no accounting records were written by these manual checks, and no
fallback provider was used. The fixes do not guarantee free-provider availability.

## Keys to remove from obsolete setups

Current source does not consume `APP_URL`, `INVOICE_GEMINI_MODEL`, Stripe keys or
price IDs, `GOOGLE_CLIENT_SECRET`, `LOG_TO_FILE`, `LOG_LEVEL`, `LOG_FILE_LEVEL`,
`PLATFORM_ANALYTICS_API_KEY`, or `RATE_LIMIT_PLATFORM_ANALYTICS`.
The current root `.env` contains some of these; its values were not changed by the
audit. Verify no external launch wrapper uses a key before removing it. Deleting
a local key does not revoke it at its provider.

Do not put the Windows bridge settings in the backend `.env`. The bridge currently
reads process environment and its desktop settings file, not dotenv. Its example
file documents this distinction. Preserve the posting journal across upgrades.

## Checks

```sh
uv run python scripts/check_config.py
uv run ruff check .
uv run pytest
cd Frontend
npm run lint
npm test
npm run build
```

The configuration check is read-only: it reports missing capabilities and unused
key **names**, validates the database address, and never connects to a database,
OCR provider or payment service. Tests disable dotenv before application imports.
For database coverage, explicitly set `ACCOUNTING_TEST_DATABASE_URL` to a disposable
PostgreSQL database. Never point it at the application database.

### Compact layout guidance (experimental, disabled)

`BANK_LAYOUT_GUIDANCE_ENABLED=false` is the versioned default. When enabled under
`library_first`, eligible digital failures get one compact structure request before
native reassembly and the existing full-document AI fallback. The stage uses
`BANK_AI_PROVIDER` and its existing model/key; no additional credential is needed.
It cannot be combined with `BANK_LOCAL_SLM_ENABLED=true`, and `ai_only` bypasses it.

Limits: four layouts, 24 KiB request envelope, 1,536 output tokens, at most one
guidance API call with no automatic retry, 90 seconds for preparation/inference
and 60 seconds for reassembly. Complete guided extraction with printed arithmetic
conflicts goes to failed validation for review, with posting blocked; incomplete
extraction still uses whole-document AI. Guidance usage remains charged in the totals even if full AI is
subsequently required; unavailable counts remain null. Do not enable it as a
verified coverage/cost improvement until the independent evaluation and live
savings gates pass. See [implementation and evaluation](COMPACT_LAYOUT_GUIDANCE.md).

### Saved pdfplumber configurations (default)

`BANK_EXTRACTION_STRATEGY=config_first` saves validated literal library configurations
in the existing company recipe registry and reuses them for matching layouts on later
statements. The separate summary call stays; invalid configuration extraction falls
back to the existing full-document AI route. The default is `config_first`; use `library_first` to roll back.
See [workflow, activation and verification](SAVED_PDF_CONFIGURATIONS.md).
