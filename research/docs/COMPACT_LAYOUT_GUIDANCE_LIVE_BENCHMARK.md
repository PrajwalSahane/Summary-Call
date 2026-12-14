# Live compact-guidance benchmark — 21 September 2026

**The current compact Gemma guidance did not improve extraction acceptance.** It accepted **0/90 valid PDFs reached (0%)**. On the identical original 72 valid fixtures, the earlier Spark and Qwen fixed-cell trials accepted 72/72; the updated approach accepted 0/72: **a 100 percentage-point regression**. Against native parsing on this deliberately difficult failure set, improvement was **0 percentage points**.

| Matched group | Native | Earlier fixed-cell Qwen | Updated Gemma guidance |
|---|---:|---:|---:|
| Original valid fixtures | 0/72 (0%) | 72/72 (100%) | 0/72 (0%) |
| Later valid holdouts reached | 0/18 (0%) | 0/18 (0%) | 0/18 (0%) |

The older word-ID trial scored Spark 35/72 (48.6%) and Qwen 34/72 (47.2%) on the original valid fixtures. The later fixed-cell Spark trial also scored 72/72. These are different model/interface combinations, not an isolated causal comparison of one change. Exactness means all available labelled fields; missing metadata/source-evidence labels remain unverified. The test set is previously used regression data, mostly synthetic, not a fresh independent release evaluation or a population-wide banking accuracy estimate.

## Coverage and stopping condition

The frozen plan contained 180 PDFs across 27 labelled families: 120 original fixtures, 50 later holdouts, and 10 public PDFs. The offline native/packet audit covered all 180 (160 packets, zero packet failures). The live run processed 149 documents across 15 families; the 150th was blocked before its provider request by the spending guard. The remaining 30 documents were not reached. All 120 original fixtures completed their attempt, while only 29 later holdouts did. The live run did **not** reach the public PDFs, including `agami-type1-00001.pdf`.

There were **137 actual guidance requests**, at most one per PDF, with **six timeouts**. Two timeouts affected valid documents and count as unsuccessful extraction. No incorrect document was accepted. Of 59 negative cases actually processed, 51 followed the expected route, four timed out, and four expected rejections instead selected AI fallback. The budget-blocked negative case is excluded from that routing denominator. Full-document AI was not executed in this stage-only run, matching the scope of the historical trials.

## Why acceptance failed

129 records reported `model_uncertain`; two reported `duplicate_column_role`. Twelve unsupported-account records preserved native rejection (reason lists also include conflicting metadata). For example, the first valid aliases fixture had correctly classified transaction columns, account number, currency, and period, but the model classified printed Opening Balance, Closing Balance, Total Debit Amount, and Total Credit Amount as `unknown`. The contract deliberately rejects unknown classifications. The raw response and source-bound evidence are retained in private diagnostics. This is observed behavior; the precise cause within model prompting versus provider schema handling has not been isolated.

No parser, prompt, or model was tuned during the frozen run. All pinned source hashes still match: **True**. The earlier mocked-provider reconstruction of the reported Agami PDF does not establish live provider success.

## Usage, cost and latency

The user explicitly authorized reusing the existing OpenRouter credential for this opt-in benchmark, with a **$5 aggregate cap**. The key was loaded into a process-local test alias and was not stored in output artifacts.

- Confirmed provider charges: **$0.02199286**.
- Six unanswered requests retained conservative reservations: **$4.718592**; these are not measured charges.
- Charged or reserved total: **$4.74058486**. Remaining cap: **$0.25941514**, below the next request's $0.786432 maximum-context reservation.
- Usage-reported requests consumed **119,962 known tokens**, median **921 per request**. Total usage is **unavailable**, because six requests supplied no usage.
- Median native-plus-guidance document time among documents with an actual request, including timeouts: **3.260 seconds**. Timeouts took approximately 90 seconds plus native preparation.
- **Full-pipeline token/cost savings and latency improvement were not measured.** The paired subset was frozen before inspecting outcomes but could not run within the remaining safely reserved budget. No savings percentage is claimed.

The previous native preservation test remains separate: **492/492 previously accepted documents unchanged**, including the 88-page HDFC reversal case. The live acceptance/release gates failed; this run does not justify rollout. Application configuration was not changed during benchmarking.

## Artifacts and checks

Private results: `var/layout-guidance/performance-2026-09-21/gemma-guidance-live.jsonl`; per-request source bindings and raw model responses: `gemma-guidance-live-traces/`; frozen corpus and implementation hashes: `comparison.manifest.json` and `run-plan.json`; summary: `comparison-status.json`. Historical sources: `Docs/INTERPRETATION_TRIAL.md`, `Docs/QWEN_TRIAL.md`, and their matching private result files.

Runner validation completed before the live run: **853 backend tests passed** against disposable PostgreSQL with mocked providers; Ruff passed; frontend lint, 10 test files, and production build passed. No application code changed during this measurement.
