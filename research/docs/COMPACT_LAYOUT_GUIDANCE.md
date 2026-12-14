# Compact bank-statement layout guidance

Implemented 21 September 2026. **Disabled by default; release gates are not met.**

The import workflow needs to interpret unfamiliar headings without asking a model
to reproduce every transaction. Removing the source bindings, ownership checks or
financial validation would let plausible classifications omit or relabel evidence.
The model therefore classifies fixed candidates; it cannot return new amounts,
coordinates, rows or executable parser instructions.

## Behavior and boundaries

With `BANK_EXTRACTION_STRATEGY=library_first` and
`BANK_LAYOUT_GUIDANCE_ENABLED=true`, the route is:

1. Run the existing native strategies. Accepted documents use no model tokens.
   If none succeeds, guidance examines the primary candidate; a failed alternate
   parser cannot attach unrelated errors to it and silently suppress guidance.
   Every attempt retains its own rejection reasons in private diagnostics.
2. For an eligible digital failure, read every page locally and build one compact
   request containing up to four distinct layouts, three aligned example rows per
   layout, and printed document label/value candidates.
3. Classify columns, supported numeric/date conventions, account/currency/period
   fields, and summary fields/scopes. Repeated identical candidates share one
   classification; conflicting values remain separate candidates.
4. Bind classifications back to original PDF words and rerun the existing
   PyMuPDF assembler. Each page recalculates column geometry, using printed table
   borders where present. Recognised decorative watermarks are excluded line by
   line; other rotated text remains a rejection. Split date ranges, timestamps,
   mixed date formats and explicitly labelled auxiliary columns retain their
   original source bindings. The native parser
   remains responsible for descriptions, references, continuations, direction,
   reversals, Decimal arithmetic, row coverage and financial reconciliation.
5. Complete guided rows with only printed arithmetic contradictions go to review
   with `accepted=false`, `review_required=true` and validation `FAILED`. Amounts
   are never repaired, and the existing validation gate blocks verification and
   posting. A model cannot resolve a contradiction in the source by rewriting it.
6. Uncertain/invalid guidance or incomplete assembly uses the existing whole-document
   AI route. Unsupported accounts/currencies/cards retain rejection. Provider
   authentication, availability and uncertain transport failures retain the
   existing actionable job failure behavior; they do not silently resubmit the
   document through another provider.

`ai_only` bypasses this stage. Scans stay on their current route. The experimental
local SLM and cloud guidance switches cannot both be enabled. No public endpoint,
transaction shape, database schema, posting rule or billing entitlement changed.
No dependency was added.

The shared fixed-cell contract is in `accounting/statement_guidance.py`; source
ownership is checked in `accounting/statement_hints.py`; cloud orchestration is in
`accounting/layout_guidance.py`. The local-model path shares the classification
and evidence rules. The configured OpenRouter/Gemini model and credentials are
reused. OpenRouter full extraction and guidance share the same transport and
privacy/price policy. Gemini guidance uses the cancellable asynchronous SDK.

## Limits and accounting

- At most **one guidance API request per upload**, with no automatic retry,
  including after HTTP 429/503. This applies to both configured providers.
  Full-document fallback, when required, retains its existing batching/retry policy.
- 24 KiB maximum serialized request envelope, including prompt and schema;
  1,536 output tokens. Whole optional example rows are removed to fit, retaining
  one complete row for each layout. Oversized essential evidence uses fallback.
- A 90-second preparation/request budget and 60-second native reassembly budget.
  Existing native-stage limits remain in effect. Cancellation propagates to the
  active request/worker. Uncertain requests are not automatically resubmitted.
- Request/output limits are application constants, not a new per-bank template
  registry. Text, grouping and sample values go to the provider; coordinates,
  hashes and source-word ownership stay local. No page images are sent by this
  stage.
- Guidance usage is included in `genai_usage` on success and after full fallback.
  Missing provider counts propagate as `null`, not measured zero, for both
  guidance and full extraction. Existing
  nullable database token columns store that state without a migration.
- `validation_report.extraction.guidance` records provider/model, request count,
  envelope bytes, elapsed time, usage completeness, reported cost and outcome.
  Native assembly retains `method=local`; the separate guidance record distinguishes
  assisted imports. Private diagnostics include the prompt, response, source
  bindings, document hash and validated hints under the existing access, quota
  and retention rules.

A failed structure attempt plus full extraction can cost more than the existing
route. No live token-savings, latency or model-accuracy claim is made from mocked
provider tests or request byte counts.

## Reported six-page PDF regression

The reported `agami-type1-00001.pdf` previously skipped guidance because a failed
alternate parser's diagonal-text error was merged into the complete native
candidate. Its watermark, adjacent headings, branch-code column and split named
dates also exposed evidence-packet gaps. These are handled by shared geometry
and source-binding code, with no bank-specific template or new dependency.

An end-to-end run of the six-page source now produced **one mocked guidance
request, zero full-document AI requests, and 162 source-bound rows**. The request
was 7,399 bytes; the local pipeline took 9.4802 seconds with an immediate mocked
provider response. Dates, debit/credit direction, amounts, balances and references
matched all 162 publisher-labelled rows. Description exactness against those
labels is not claimed because the labels differ from printed wrapping.

The PDF itself contains **20 printed running-balance mismatches**. Those remain
visible with validation `FAILED`, zero automatic corrections and posting blocked.
This is complete extraction for review, not successful financial acceptance.
The automated test mocks a manually classified structure; real model output,
provider latency, token savings and cost remain unmeasured. The versioned results
summary records this separately from release evaluation.

## Reproducible evaluation

`python scripts/benchmark_layout_guidance.py` defaults to **offline** native
extraction and packet-size inspection. It disables dotenv, clears application
provider/database credentials, and does not call a provider unless `--live` is
explicitly supplied.

```sh
uv run python scripts/benchmark_layout_guidance.py \
  --manifest /absolute/path/to/audited-manifest.json \
  --output var/layout-guidance/new-offline-run.jsonl
```

Manifest records require `id`, `path`, `sha256`, `family`, `expected_route`, and
checksum-bound gold (`gold_path` plus `gold_sha256`, or inline `gold` with a SHA-256
of compact, sorted-key JSON). Paths are relative to the source manifest. Duplicate
PDFs and mismatched/missing checksums fail before extraction. Every run saves a
frozen manifest before processing; existing run files are never overwritten.

Only non-synthetic records explicitly marked `split=independent`,
`previously_used=false`, with a source URL and independent audit qualify for the
release corpus. The `audit` must include a reviewer, verification date,
`rendered_pages_verified=true`, and `verified_fields` covering all scored row and
metadata fields plus page numbers/source rectangles. These declarations record
human verification; the runner does not perform or claim a visual audit itself.
Previously inspected documents and all synthetic cases remain regression data.

Live comparison additionally requires a **test-only**
`ACCOUNTING_GUIDANCE_TEST_API_KEY` and `--max-spend-usd`:

```sh
uv run python scripts/benchmark_layout_guidance.py \
  --manifest /absolute/path/to/audited-manifest.json \
  --output var/layout-guidance/new-live-run.jsonl \
  --live --max-spend-usd 2
```

To compare the guidance stage with the earlier Spark/Qwen trials, also pass
`--guidance-only`. That mode runs native extraction followed by the actual
configured guidance provider, but records full-AI fallback as a decision instead
of executing it. It reports exactness on labelled fields separately from fully
labelled exactness. Explicit `purpose=routing` records may omit transaction gold;
they never enter row-accuracy or independent-evaluation claims. All PDF hashes
and available label hashes are still checked. Authentication, credit and model
availability rejections stop the run rather than repeating them across the corpus.
This stage-only score cannot pass a full-pipeline cost-savings or release gate.
Use the ordinary paired live mode for those measurements. A spending cap applies
to one invocation; subtract previously charged/reserved amounts before starting
another invocation under a shared user-approved budget.

The runner uses the same model for both pipelines (default
`google/gemma-4-31b-it`; override with `--model`). It compares guidance disabled
against guidance enabled, including failed guidance, full fallbacks and full-extraction retries. Ledger/database
work, including company-name lookup, is excluded. Both pipelines therefore use
the same empty company hint. Before each attempt it reserves full-context input
plus the request's explicit `max_tokens` output limit (or full-context output
when no limit is set), using the model's published context length and the
application's routing price ceilings. Reported costs release unused reservations; missing costs
retain the full reservation. A budget stop retains completed results and fails
the complete-run gate. A credit-limited test key provides an additional provider
spending boundary.

Release requires all gates: at least 20 independently verified valid digital PDFs
across five independent layout families; at least 90% exact acceptance; no known
incorrect accepted document; unchanged previously accepted native results; lower
aggregate tokens; and at least 80% median reduction for recovered statements of
ten or more pages. Unknown usage or an incomplete comparison cannot pass the
corresponding gate. Financial agreement alone is not exactness: missing labels,
changed descriptions/references, row order and duplicate multiplicity matter.

## Current verification and remaining gates

The existing external audit contains ten already-used sources, only five in scope;
three have independent row labels and some source rectangles remain unverified.
See `INTERPRETATION_PUBLIC_AUDIT.md`. None qualifies as a new independently audited
statement for this feature: the shortfall is **20 documents and five families**.
No fixtures were relabelled as fresh evidence, and no paid provider was called.

Automated tests cover source-bound metadata recovery; split, signed and Dr/Cr
amounts; wrapped headings and continuations; changed margins; early/middle
summaries; sparse balances; damaged/missing financial rows; response/schema
attacks; request limits; single-request limits/cancellation; uncertain usage; pipeline
fallback accounting; and spending/release gates. They prove these implementation
boundaries, not model generalization.

Final verification: `uv run ruff check .` passed; `uv run pytest` passed all
850 tests in 249.12 seconds with an explicit disposable PostgreSQL database and
mocked paid providers. Frontend `npm run lint`, `npm test` and `npm run build`
also passed. The disposable database was removed after testing.

The initial v1 offline packet audit used 180 already-used regression PDFs across 27 labelled
families. Guidance was eligible on 158; all 158 packets fit without a budget
failure. Their serialized requests measured 6,183–7,766 bytes (median 6,628),
including prompt and schema. The other 22 retained their existing routes. This
audit made zero provider calls; tokens, provider cost, live latency and model
acceptance remain unmeasured. See [verification results](COMPACT_LAYOUT_GUIDANCE_RESULTS.json)
for the final automated and native-regression checks.

After the routing/geometry fix, all 158 previously eligible regression packets
were rebuilt with prompt `compact-structure-v2`: zero failures, 6,401–8,004 bytes
(median 6,858), still below the 24 KiB bound. No provider was called.

All 492 previously accepted native regression documents matched the pre-change
parser snapshot in full transactions (including source rectangles and reversal
evidence), metadata, summaries and printed summary evidence. The comparison
includes the 88-page HDFC statement with 767 transactions and its signed reversal,
a 297-page statement with 2,226 transactions, and the 500-page, 10,000-transaction
boundary case. These are preservation checks on historical data, separate from
the independent model-accuracy gate.

The feature remains off until the independent corpus and live comparison gates
pass. Rollback is `BANK_LAYOUT_GUIDANCE_ENABLED=false`. Source/model records and
full local results remain private in ignored `var/layout-guidance/`; the versioned
results summary contains only counts, timings and gate status.

## Verified fallback fix

[COMPACT_LAYOUT_GUIDANCE_FIX.md](COMPACT_LAYOUT_GUIDANCE_FIX.md) records the
`compact-structure-v4` prompt/schema fix, live one-call upload verification,
remaining unsupported layouts, test results, and the shared spending-cap audit.

## Structural guidance update

[COMPACT_LAYOUT_GUIDANCE_STRUCTURE_FIX.md](COMPACT_LAYOUT_GUIDANCE_STRUCTURE_FIX.md)
records the subsequent `compact-structure-v9` implementation and live evaluation.
Guidance can now correct provisional column grouping by assigning every original
heading token a role. Physical boundaries are recalculated per page. It also
classifies source-bound unfamiliar metadata, every word of document titles, and
eligible detached nonfinancial disclosures. No model-supplied amounts or parsing
code are accepted. At most one guidance request is made; native-only success
still uses zero model tokens. Unsupported or incomplete extraction retains
fallback. Earlier measurements above remain historical results.
