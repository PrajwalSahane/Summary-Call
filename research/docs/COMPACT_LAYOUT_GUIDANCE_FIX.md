# Compact guidance fallback fix — 21 September 2026

## Workflow and plan

Readable digital statements that native parsing cannot interpret should receive one compact structure call, followed by source-bound native reassembly. Correct guidance must not fall through to whole-document AI. Removing the classifications or bypassing validation would lose column/metadata meanings or permit incomplete financial records.

Completed steps:
1. Trace the provider request, actual returned classifications, source binding, parser validation and upload routing.
2. Correct the compact prompt and simplify its constrained enums, keeping all source ownership and financial checks.
3. Test the contract and invalid responses; replay the observed live Agami response through the upload path; run varied live verification within the existing cap.
4. Run backend/frontend checks and record remaining limits.

## Root cause and change

The previous compact prompt said “Additional document fields” and listed metadata, but omitted the summary role definitions supplied by the earlier local-model prompt. Live Gemma responses classified printed opening/closing balances and debit/credit totals as `unknown`. The field schemas also used nested `anyOf` unions of string enums. Version 3 explicitly describes all summary roles and scopes and emits flat enums derived from the existing allowed types, without broadening what is accepted.

Live verification then exposed a separate date ambiguity on the reported Agami PDF: the model selected `day_first` from the transaction date while overlooking the named-month value date. Version 4 explicitly defines `date_order` across every date-role column, explains timestamps, and gives a mixed numeric/named example. These changes were evaluated together, not as an ablation proving which schema/prompt component caused each gain.

Unknown classifications still trigger fallback. No values are invented, no financial checks are removed, and no retries or extra model calls are introduced. The parser, native-only route, flag default, posting rules and application `.env` are unchanged. No dependencies or database migration were added.

## Live results

Model: `google/gemma-4-31b-it`, existing authorized OpenRouter credential. The same 39 selected PDFs were tested with versions 3 and 4, with first-valid/first-financial-negative selection per family plus both public Agami examples. This is development/regression verification, not an independent release evaluation.

| Final version 4 check | Result |
|---|---|
| Original valid layout families sampled | **12/12 exact on available labels**, versus 0/12 in the old live run |
| Later metadata/layout holdouts | 0/5; retain fallback |
| Public PDFs requiring OCR | 0/3; retain existing OCR/fallback eligibility |
| All valid PDFs in this verification | **12/20 (60%)** |
| Financial negatives | No incorrect acceptance; 18/19 followed expected fallback/review, one rejected an unsupported date convention |
| Guidance requests | 36 for 39 PDFs; at most one per eligible PDF |
| Provider-reported tokens | 48,556, including failed guidance |
| Provider-reported cost | $0.03789200 |
| Median assisted-document latency | 2.853 seconds |

The five later holdouts still expose source candidate/account-format and incidental-metadata limitations (for example an alphanumeric account identifier merged into the currency label and pagination candidates). The second Agami layout also has unresolved geometry and remains on fallback. These are not claimed fixed. Missing labels remain unverified. Full-pipeline cost savings and the independent release gates are not established by this run.

## Actual upload extraction verification

A separate opt-in run called the actual `_extract_pdf` upload extraction function with database/ledger lookups stubbed and an unexpected-full-AI guard. The guard was never invoked:

| PDF | Guidance calls | Full-AI calls | Result |
|---|---:|---:|---|
| `agami-type1-00001.pdf` (6 pages) | **1** | **0** | **162 transactions**, review required, 20 source balance mismatches |
| Valid aliases fixture | **1** | **0** | 6 transactions, `PASSED OK` |

Agami used 1,311 input + 141 output tokens, cost $0.00112425 and took 10.590 seconds end-to-end; the valid fixture used 1,167 + 161 tokens, cost $0.00103625 and took 3.060 seconds. The Agami status remains `FAILED` and posting is blocked because its printed arithmetic is inconsistent. Retaining complete source transactions for review does not count as valid-document acceptance.

The Agami regression fixture now stores the real observed classification and PDF checksum, containing no account values or transaction text. The automated upload test replays it and asserts one HTTP request, zero full-AI calls, all 162 dates/amounts/directions/references and source rectangles, all 20 mismatches, and blocked posting. Automated tests do not call paid providers.

## Budget and checks

The original $5 aggregate cap and authorization to use the existing key were retained. The benchmark previously reserved the entire context window for both input and output, despite guidance enforcing `max_tokens=1536`. The corrected upper bound reserves the full 262,144 input tokens at $1/million plus 1,536 output tokens at $2/million: **$0.265216 per unknown request**, still conservative. The six old request bodies were checked before recalculation; their missing costs were not treated as zero. Default uncapped-output requests still reserve a full context for output, and every retry reserves independently.

Across the old benchmark, v3/v4 verification and targeted upload checks: confirmed provider cost **$0.09632136**, unknown-timeout reservation **$1.59129600**, total charged/reserved **$1.68761736**, below $5. The original benchmark results remain preserved with their original stopping calculation; the audit amendment is in the new run plan.

Checks: **859 backend tests passed** against disposable PostgreSQL (removed afterward); **81 final focused tests passed** after the final prompt/recorded-response change; Ruff, frontend lint, **42 frontend tests**, production build and diff whitespace checks passed. The main production bundle remains 422.92 kB / 140.21 kB gzip.

Restart the backend/worker to load the updated prompt. With the user's existing `BANK_LAYOUT_GUIDANCE_ENABLED=true`, no additional `.env` change is needed. The default remains false and unsupported documents retain fallback.

Private evidence: `var/layout-guidance/fix-2026-09-21/` contains both frozen run plans, verification manifest, per-document JSONL and model/source diagnostics, plus `upload-live.json`. Public aggregate results: `Docs/COMPACT_LAYOUT_GUIDANCE_FIX_RESULTS.json`.
