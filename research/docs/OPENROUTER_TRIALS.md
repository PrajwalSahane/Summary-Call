# OpenRouter trial — 12 September 2026

OpenRouter is now an optional bank extraction provider. **Local testing selects
`google/gemma-4-31b-it:free`**, following the user's request to try it in the app.
Restart the backend to load the updated `.env`. Gemini remains the versioned
default and an available backup; its SDK, native PDF input, prompts and summary
path are retained. No dependency, database migration or frontend change was needed.

## Actual live results

The supplied key authenticated successfully. Before the document reproductions,
OpenRouter's credits API reported **$0 purchased credits and $0 usage**.
The first four trials used generated statement pages only. Subsequent,
explicitly approved reproductions used the user's selected 15-page text PDF;
Mistral OCR and database access were blocked for those tests. No Gemini service or
payment purchase was used for any of these trials.

| Trial | Model | HTTP result | Time to rejection | Extraction result |
| --- | --- | --- | --- | --- |
| 1 | `google/gemma-4-31b-it:free` | 429 | 1.472 s | None |
| 2, several minutes later | `google/gemma-4-31b-it:free` | 429, upstream Google AI Studio throttling | 1.279 s | None |
| 3, connectivity check with data collection denied | `google/gemma-4-31b-it:free` | 429, upstream Google AI Studio throttling | Not benchmarked | None |
| 4, actual adapter with one generated PDF page | `google/gemma-4-31b-it:free` | 429 | Not benchmarked | None |
| 5, user-approved 15-page text PDF through the extraction pipeline | `google/gemma-4-31b-it:free` | 429, upstream Google AI Studio throttling | Not separately benchmarked | None |
| 6, same approved PDF with three retries | `google/gemma-4-31b-it:free` | 429 on all four attempts, upstream Google AI Studio throttling | 57.10 s including preprocessing/backoff | None |

These are rejection timings, **not inference speed measurements**. There were no
successful completions, so accuracy, sustained RPM/RPD and paid-provider latency
remain unverified. The paid endpoint was not called because the account had no
credits. Free upstream throttling is not evidence of a problem with the key.

The manual runner prepares two pages with six synthetic transactions, exact paise,
cash/self transfers, two distinct same-amount transactions and printed totals.
It can check images plus markdown, images only and statement summary extraction.
The first two runs stopped at their first rejected case; the remaining cases did
not run. The third request contained only a synthetic JSON connectivity prompt,
and reached the provider with data collection denied; it returned no completion.
Each request restricts all provider prices to zero and disables hidden
fallbacks. No automatic retries or load testing are performed by this runner.

After a reported 15-page upload failed with only a generic job-failure log, trial
4 reproduced HTTP 429 using one synthetic page through the actual summary adapter.
The historical upload's exact error was not retained, so it cannot be proven from
that log alone. The PDF extraction had completed; failure occurred in the AI phase.
At that stage, free statements ran the summary first and serialized subsequent
transaction calls, preserving the configured overlap/tail behavior. The user has
since requested five parallel API requests and four new pages plus one overlapping
page per transaction request; see [current configuration](CONFIGURATION.md).
Safe failure reasons are
logged without financial content or raw provider response bodies. This reduces
wasted quota and improves diagnosis; it cannot guarantee free-provider capacity.

Trial 5 completed local text extraction for all 15 pages and then failed on the
first summary request. The response identified Google AI Studio upstream
throttling, with no privacy-mismatch indication. There were no transaction-batch
requests or database calls, and the source hash was unchanged. Total pipeline
time to failure was 4.21 seconds; this is not an inference speed measurement.
The user-selected file was therefore reproduced directly, rather than inferring
its failure solely from synthetic checks. No application code was changed for
this final reproduction.

Trial 6 followed the user's explicit request for three retries. The initial
summary request and all three retries returned HTTP 429 from Google AI Studio
upstream throttling. Waits were 5, 10 and 20 seconds. No transaction batches or
database calls ran; the source hash was unchanged. Retries are now implemented,
but no successful live extraction has been obtained from this free endpoint.

## Integration and recovery

- Backend credentials are stored in ignored `.env`, with local permissions `0600`.
  No key was added to source, frontend code or reports.
- Following these trials, direct Google AI Studio is selected locally with
  `BANK_AI_PROVIDER=gemini` and the existing `GEMINI_MODEL=gemma-4-31b-it`.
  Restart the backend to apply the selection. OpenRouter's implementation,
  credentials and model setting remain unchanged for later use; select
  `BANK_AI_PROVIDER=openrouter` and restart to use it again.
- Both providers share prompts, page ownership, Decimal validation and the existing
  admission/persistence pipeline. OpenRouter renders bounded page images locally.
- Free Gemma requests use JSON mode with the shared schema in the prompt and
  backend validation. Paid-model requests retain strict schema mode. Application
  requests deny provider data collection and disable hidden provider fallback.
  The first two synthetic trials permitted collection; the manual runner now
  shares the application's denied-collection policy and free-model payload.
- Incomplete, refused or invalid responses cannot become statement records.
  OpenRouter now permits three retries after the initial request for explicit
  HTTP 429/503 responses, following the user's request. Backoff is 5/10/20 seconds;
  a longer `Retry-After` is respected, and waits above 60 seconds are deferred to a
  later manual retry. Timeouts and dropped
  connections preserve uncertain-job handling; they never trigger automatic
  Gemini resubmission, which could duplicate processing and cost.

See [configuration instructions](CONFIGURATION.md#optional-openrouter-extraction)
for selection, token limits and routing price ceilings. Those ceilings are not a
total spending budget; a provider key credit limit can bound total spend.

## Remaining live verification

Local free testing can start after restarting `uv run main.py`. Verify exact
rows/totals, repeatability and elapsed time on test statements when the upstream
provider has capacity. The latest connectivity check still returned 429.
Paid testing would additionally require credits and verification of its strict
schema, vision and privacy settings. Availability and extraction quality have
not been established by mocked tests.

Run the free-only manual trial with:

```sh
uv run python scripts/trial_openrouter.py
```

It appends counter-only results to `/tmp/accounting-openrouter-trials.json`.
Automated regression tests mock both providers and do not run this live script.

## Verification completed

- `uv run ruff check .`: passed.
- `uv run pytest`: **225 passed in 67.83 seconds**, with dotenv disabled and an
  explicit disposable `ACCOUNTING_TEST_DATABASE_URL`. No application database or
  production provider credentials were used by automated tests.
- The focused extraction/provider/diagnostic checks also passed: **50 tests in 2.27 seconds**.
- In `Frontend`, `npm run lint`, `npm test` (**28 passed**) and `npm run build`:
  passed with Node 24. Startup JavaScript remains 139.15 kB gzip.
- The configuration check passed; free OpenRouter Gemma is selected and both provider credential
  settings are retained. Secret scanning found no OpenRouter key in source files.

New coverage includes strict vision payloads, exact large decimal amounts,
truncation/refusal failures, retry bounds, long throttle responses, dropped
connections and timeouts, provider selection, missing configuration before OCR,
page overlap for both providers, and the retained native Gemini PDF request.
Free activation adds checks for JSON-mode statement/summary requests with shared
schemas, zero routing prices, retained privacy restrictions, rejection of missing
transaction arrays, and bounded retries after explicit provider rejection.
The earlier failure tests verified serial free requests despite higher configured
concurrency. Current tests instead verify the requested five concurrent calls,
including the summary, and safe rejection logging without exception contents.
Retry coverage checks four-attempt exhaustion for free and paid models on 429/503,
successful recovery on the final retry, exponential backoff, numeric/HTTP-date
`Retry-After`, and no retries for permanent or uncertain failures.
