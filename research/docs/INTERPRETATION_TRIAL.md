# Fixed-cell interpretation and independent geometry trial

Dates: 19–20 September 2026. Status: implemented and evaluated; assisted extraction
remains disabled. No deployment, Git push, paid extraction, production database
or live Tally was used. Trial libraries are isolated from the application lock.

## Changes and why they are needed

The customer workflow is importing a digital statement whose printed headings
are unfamiliar or move between pages. The old model interface required copying
source word IDs as well as interpreting them; valid JSON did not establish that
the meanings were correct. The new interface supplies fixed physical cells and
asks for one meaning per cell. Removing the source bindings or validation would
allow a plausible model response to move, omit or relabel financial evidence.

- `accounting/local_slm.py` supplies `c0`, `c1`, etc. and complete aligned body
  examples. A strict, request-specific Pydantic schema requires every cell,
  forbids extra keys, and permits `unknown` only as a fallback decision. Duplicate
  JSON keys and duplicate meanings are rejected. IDs, coordinates and values stay
  in application-owned bindings; the model cannot generate transactions.
- Summaries use fixed label/value pairs. The model classifies their meaning and
  scope; original amounts, signs and source IDs remain unchanged.
- `statement_hints.py` fingerprints ordered heading cells independently of page
  coordinates. Each page still recalculates boundaries and validates body
  ownership. Equal headings do not authorize carrying coordinates across pages.
- `statement_metadata.py` receives explicit heading regions. A table heading
  such as “Bank trace” no longer becomes an issuing-bank identity. Genuine bank
  and account conflicts still cause rejection.
- Competing monetary conventions (split debit/credit plus another amount or
  direction column) cannot silently discard a financial column. The shared
  resolver rejects them before reconciliation.
- Private diagnostics show each physical cell, its proposed/validated meaning,
  native words, continuation evidence and rejection reasons. A distant footer
  no longer inherits the colour of the preceding summary block.

The native success path still returns before making model requests. One shared
assembler and Decimal validation remain authoritative. The 180-second native,
60-second attempt, and 90+60-second assisted budgets remain unchanged. Scanned
and unsupported routes, cancellation, public endpoints and transaction fields
are retained. No bank-template registry, model ensemble or new service was added.

## Frozen development ablation

The old 120 fixtures are development/regression data, including their formerly
held-out families. Labels were not used by the application or the real models.
The offline oracle worksheet is restricted to the original fixture hashes.

| Experiment | Exact valid extraction / 72 | Damaged cases: fallback / reject | Incorrect accepted |
|---|---:|---:|---:|
| Frozen native parser | 0 | 36 / 12 | 0 |
| Current native parser | 0 | 36 / 12 | 0 |
| Frozen parser + manually verified meanings | 66 | 36 / 12 | 0 |
| Current parser + manually verified meanings | 72 | 36 / 12 | 0 |
| Previous Spark word-ID interface | 35 | See historical report | 0 |
| Previous Qwen word-ID interface | 34 | See historical report | 0 |
| Spark, fixed cells | **72** | 36 / 12 | **0** |
| Qwen, fixed cells | **72** | 36 / 12 | **0** |

The six oracle gains are the wrapped-header metadata defect. The real-model
gains also include improved interpretation and reuse across margin changes;
they cannot all be attributed to changing the model alone. Spark and Qwen saw
identical payloads on all 108 eligible development documents, with the same
prompt hash, sampling limits, non-thinking mode, temperature zero and one slot.

Qwen was selected **before** the fresh model evaluation because correctness tied
and its median accepted-document latency was 4.015 seconds versus Spark's 5.077
seconds. First document latencies were 43.829 and 55.096 seconds respectively;
these are single cold observations, not startup or production guarantees.
Warm request-only medians (excluding the first document) were 2.419 seconds for
Spark and 1.876 seconds for Qwen. Median input/output token counts per eligible
document were 1,425/110 and 1,338/85 respectively, recorded separately from paid
provider usage. Extraction-worker high-water RSS was about 91 MiB for both model
trials. A whole-GPU snapshot with Qwen resident showed 3,203 MiB used of 8,188 MiB;
this includes display/other allocations and is not a per-process peak measurement.
The selected model is used in offline evaluation only. Existing application
defaults have not been switched or enabled.

## Historical statements and independent evaluation

The historical 1,021-case corpus retains **489 local / 487 fallback / 45 rejected**.
Every previously accepted document matches ordered canonical rows, metadata and
summaries. The frozen baseline initially timed out on the 10,000-record case
under concurrent load; its separate successful retry is included in the 489.
That retry is disclosed rather than counted as a coverage gain.

The seven private digital statements retain **3,900 rows**. `newhdfc.pdf` retains
**88 pages and 767 rows**, source reversal evidence and both total meanings.
Current HDFC rows, metadata and summaries were compared directly with the prior
regression output. Baseline equality is not independent ground truth: private
descriptions and references without verified labels remain unverified.

HDFC's printed debit/credit totals are **654,993.02 / 679,427.00**, with 668 debit
and 99 credit entries. Normalized accounting totals are **655,087.95 / 679,521.93**,
with 667 withdrawals and 100 deposits. The one printed debit of **−94.93** becomes
a positive deposit; both representations reach closing balance **24,433.98**.
The audit reads `summary_evidence.printed_summary` and `source_reversal`, not a
keyword search in narration or a mislabeled copy of normalized totals.

The first 50 fresh fixtures were frozen before evaluation, but the later source
audit found generator defects: hardcoded periods could exclude their own dates;
wrapping removed printed slash punctuation; one continuation fragment was never
printed; some printed counts were wrong; the purported zero-net omission removed
unequal amounts. Positive manifest routes were also incorrectly labelled `ai`.
The frozen files and first result remain available for audit. They must **not**
be used to claim either 0% accuracy on 30 valid statements or a clean blind test.

The first run accepted none of the 50 documents. Separately from fixture defects,
it exposed unrecognized `Account identifier` / `Denomination` / `Cycle` metadata,
unresolved date-like text, uncertain “Running total” interpretation, and narration
or reference mismatches in rejected candidates. These are unresolved coverage
issues, not permission to weaken validation. Corrected fixture results are
reported as regression data; no parser or prompt tuning uses their outcomes.

The corrected **v3** corpus passed a separate rendered-word/financial-label audit
and was then evaluated with the unchanged selected Qwen classifier. Result:
**0/30 valid documents accepted**, 10/20 negative cases took their expected AI
route, and 10/20 fell back to AI instead of the expected explicit rejection.
No incorrect document was accepted. The principal reasons remain
`missing_account_number`, `unresolved_date_content`, `model_uncertain` and
`unresolved_table_content`. This is a failed coverage gate. Original run records
retain the generator's old `split=holdout` tag; the corrected manifest and this
report explicitly classify v3 as regression data, not blind evidence.
The frozen native baseline was separately rerun on the corrected PDFs and also
accepted none. These cases therefore demonstrate unresolved coverage, not a
regression from previously accepted native documents.

The public audit has **10 known sources across 10 claimed families**, of which
only five are in-scope Indian-style candidates and five are unsupported controls.
It does not satisfy the requested twenty statements across ten in-scope layouts.
No new external-layout recovery has been established. See
[source and label audit](INTERPRETATION_PUBLIC_AUDIT.md). Source defects and
insufficient independent labels remain separate from parser defects.

## Geometry experiments

`scripts/trial_statement_geometry.py` returns rectangles and native-word ownership,
never provider-exported transaction values. `scripts/score_statement_geometry.py`
feeds those boundaries through the shared assembler using the frozen Qwen source
classifications. This is an offline geometry ablation on already-classified
headers; it does not claim to rescue arbitrary missing header detection.

The locked Camelot 2.0.0 Network and Hybrid environments contain no OCR or
language-model extra. Each saw 34 inputs: twelve valid development examples,
twelve damaged examples, and ten public controls. Ten public inputs were skipped
by the existing native-source/unsupported preflight and are **not** geometry
extractions. Both methods accepted **10/12** valid development documents exactly,
accepted **0/12** damaged documents, and added **zero** recoveries over the current
classifier with native geometry. Wrapped headings had ambiguous cell ownership;
continuations had words crossing predicted cell boundaries. Neither earns
integration. Initial scoring files with a Decimal serialization error are
superseded by `*-scored-final.jsonl` and excluded from findings.

Adapters reject non-finite/out-of-page coordinates, overlapping or missing word
ownership and ambiguous cells. Network access is blocked during inference. Each
geometry process has a hard 60-second limit, including native extension work.
The application does not import either trial provider.

With fresh bounded processes, Network's median detector time including process
startup was 0.529 seconds and Hybrid's was 1.174 seconds over the 24 inputs that
passed native preflight. Peak worker RSS was 96.1 MiB and 318.2 MiB respectively.
These are small synthetic-document measurements, not long-statement guarantees.

Docling 2.129.0 was actually run after both pinned model checksums passed, using
TableFormer Accurate, Heron layout detection, four CPU threads, OCR off, remote
services off and all generative enrichment off. On the same 34 inputs it produced
**no tables in all 24 eligible development PDFs**, with ten explicit preflight
skips. Consequently it recovered **0/12** valid documents and accepted **0/12**
negative documents. This is a layout-detection failure, not evidence that its
table-structure model misread transaction values. An additional layout audit
reported successful conversion, twenty text items, no conversion errors and no
table clusters on the alias example.

A separate previously accepted ruled-table control (`digital-0001`) successfully
produced one table. That confirms the configured pipeline can detect and process
a table; it is a sanity check, not a new recovery or part of the 34-case accuracy
denominator. Its 31 matched cell boxes surround content, not the full printed
grid; the adapter does not yet reconstruct grid boundaries from those matches.
This is an additional limitation for future detected-table experiments, distinct
from the observed failure to detect any tables in the scored sample.
Median process time for the 24 eligible inputs was 8.904 seconds,
including imports/model loading, with peak worker RSS 1,477.8 MiB. One duplicate
layout audit overlapped briefly with the trial; timings are observational, not an
isolated hardware benchmark. Download time is excluded. The environment occupies
about 5.3 GiB plus 367 MiB of model weights. See the
[isolated trial instructions](../scripts/geometry-trial/README.md).

Neither provider adds a correct recovery on this development comparison. Neither
is integrated. The limited sparse synthetic sample and unavailable external
coverage do not support a general ranking of these libraries on bank statements.

## Runtime, diagnostics and limits

Real Spark and Qwen checks passed concurrent requests and three concurrent
documents, cancellation releasing the model slot, propagated job cancellation,
context limits, unavailable runtime, extraction deadlines, loopback
authentication, adversarial document text and a summary outside the last two
pages. External providers were blocked throughout these checks.

Paired native timings varied by less than 1% in representative samples, including
the extended HDFC and both boundaries. Diagnostics were measured separately:
0.637 → 1.163 seconds for the small sample and 3.391 → 5.910 seconds for the medium
sample. The >20% increase is source/overlay rendering overhead, not a native
extraction regression. See [measurement method](INTERPRETATION_PERFORMANCE.md).

The private index is `var/interpretation-trial/diagnostics.html`. It links success,
changed-margin and failed-source viewers with original/annotated images and
model/source evidence. HDFC pages 1, 54 and 88 were visually checked; page 54
shows the original negative debit. Diagnostic retention, quota limits, escaping
and private permissions retain the existing implementation. No diagnostic path
or raw prompt is returned through customer APIs.

Remaining limitations include unfamiliar metadata labels, ambiguous headings,
complex continuations, attached Dr/Cr evidence in the guidance sampler and
unsupported multi-account/currency/card documents. Correctly falling back is
safer than accepting incorrect data, but is not counted as extraction success.

## Reproduction and enablement

Validation completed with **740 pytest tests passing** against an explicitly
disposable PostgreSQL 16 instance. Ruff, frontend lint, all ten frontend tests,
and the production build passed. Startup JavaScript remains 420.39 kB (139.31 kB
gzip). The disposable database and trial SLM servers were stopped after checks.
External OCR/LLM connections were blocked throughout automated evaluation.

Committed summaries include [per-document comparisons](INTERPRETATION_TRIAL_RESULTS.csv),
[per-attempt timings and rejection reasons](INTERPRETATION_ATTEMPTS.csv), and
[geometry measurements](INTERPRETATION_GEOMETRY.csv), plus
[the machine-readable audit](INTERPRETATION_TRIAL_SUMMARY.json). Full source
text, candidates, model prompts and images remain private in ignored `var/`.

Use the existing manifests and `scripts/restore_statement_corpus.py`; keep PDF
binaries, private labels, model weights and full traces outside Git. Source/model
checksums and prompt/code fingerprints accompany each run in
`var/interpretation-trial/*.run.json`.

```sh
UV_CACHE_DIR=/tmp/accounting-uv-cache uv run --frozen python scripts/benchmark_interpretation.py --model qwen --manifest var/slm-evaluation/generated/manifest.json --output var/interpretation-trial/new-qwen-run.jsonl
UV_CACHE_DIR=/tmp/accounting-uv-cache uv run --frozen python scripts/benchmark_interpretation.py --model oracle --parser-root var/interpretation-trial/baseline-code --manifest var/slm-evaluation/generated/manifest.json --output var/interpretation-trial/new-oracle-run.jsonl
UV_CACHE_DIR=/tmp/accounting-uv-cache uv run --frozen python scripts/summarize_interpretation_trial.py
```

Start the pinned runtime using `scripts/trial_qwen_slm.py start` or
`scripts/local_slm_runtime.py start` before its corresponding benchmark. Use one
model at a time. The runners refuse overwriting result files and verify source
and label hashes before inference. No `.env` credentials are needed.

Regenerate corrected fixtures into a **new** directory using
`scripts/generate_interpretation_holdouts.py --output var/interpretation-v3-repro`.
Benchmark its adjacent `manifest.json`; committed manifest copies contain
PDF-relative names and are inventories, not directories containing the binaries.
Compare regenerated PDF/gold hashes with the committed v3 manifest before use.
The generator refuses to overwrite existing PDFs or a frozen manifest copy.

Enablement gates are **not met**: no defensible ≥27/30 untouched fresh-positive
result, insufficient external coverage/labels, and no three-layout external
recovery. `BANK_LOCAL_SLM_ENABLED=false` therefore remains in local configuration
and production enablement remains prohibited. The retained changes improve the
interface and fix demonstrated defects; they do not justify an accuracy promise.
