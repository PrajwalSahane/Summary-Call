# Library-first bank statement extraction

Latest implementation: [fixed-cell interpretation and geometry trial](INTERPRETATION_TRIAL.md).
Both Spark and Qwen recovered 72/72 development positives with the new contract,
up from 35/72 and 34/72 respectively. This is development coverage, not customer
accuracy. Independent evaluation and external-layout gates have not passed;
`BANK_LOCAL_SLM_ENABLED=false` remains unchanged. The report separates fixture
defects, safe fallback, actual extraction, geometry results and unresolved work.

The historical sections below describe the earlier word-ID contract.
The earlier [Qwen3.5-4B trial](QWEN_TRIAL.md) tested 120 labelled
synthetic PDFs and 17 existing-document checks. Qwen recovered 34/72 valid
synthetic cases versus Spark's 35/72; both retained zero known incorrect
accepted results in labelled fields. The assisted feature remains disabled.

## Local Spark guidance evaluation — 19 September 2026

**Implemented, tested, and left disabled.** `BANK_LOCAL_SLM_ENABLED=false`
remains the default, with no local `.env` override. Production enablement is
rejected by settings validation. The accuracy gate did not pass: 12 of 18
held-out positive PDFs extracted exactly (66.7%, versus the required 90%), and
the held-out wrapped-heading family had no accepted recovery. This is an
experimental recovery path, not a claim of universal statement accuracy.

The delivery includes [per-document results](SLM_EXTRACTION_RESULTS.csv),
[machine-readable results and gates](SLM_EXTRACTION_SUMMARY.json),
[runtime pins](../scripts/fixtures/local_slm_runtime.json), and the reproducible
[120-case manifest](../scripts/fixtures/slm_cases_manifest.json). Financial
source files, complete candidates, model inputs and diagnostic images remain
in ignored local directories. The private example index is
`var/slm-evaluation/diagnostics.html`.

### Implementation and safeguards

The four native attempts still run first. An accepted native candidate returns
without importing or calling the model client. Scanned documents, unsupported
documents and conflicting native candidates retain their existing decisions.
Only an eligible native failure can enter the assisted stage; a rejected or
unavailable assisted result returns to the existing whole-document AI route.

- `statement_hints.py` reads every page through the native PyMuPDF adapter,
  independently of diagnostic settings. It records source hashes, page/word
  IDs, original text, coordinates and physical order. It finds heading bands
  without requiring their labels to match the existing vocabulary, groups
  nearby heading fragments, and collects printed summary candidates throughout
  the document. Repeated identical header signatures are collapsed to their
  earliest representative. Initial requests interpret up to two distinct
  header regions and summary blocks; changed structures consume the remaining
  request budget. Tail summaries have priority, but earlier summaries are
  included. This conservative sampler does not support arbitrary heading-free
  tables or every vertically stacked summary layout.
- `local_slm.py` sends structured source text to the authenticated loopback
  server. Pydantic forbids extra fields, executable instructions, replacement
  rows and generated amounts. The JSON grammar constrains source-ID choices;
  application checks independently require complete heading groups and complete
  label/value pairs, reject overlapping ownership, validate known printed
  labels and amount conventions, and bind hints to the PDF hash. Model
  uncertainty, malformed responses and conflicting mappings fail closed.
- The optional hint input in `local_statement.py` supplies geometry to the
  **same assembler and financial validator** used by native extraction. There
  is no second transaction extractor, amount repair, bank-template registry,
  fine-tuning or cross-document learning. Every page must remain compatible
  with its verified layout; date ownership, continuation handling, source
  rectangles, duplicate multiplicity, sparse balances and independent printed
  monetary checks remain required.
- Source-column totals and normalized accounting totals remain separate.
  `newhdfc.pdf` retains its signed-debit reversal evidence and both total
  representations. Local amount autocorrection remains disabled.
- Sampling, queueing and inference share a 90-second deadline; the assisted
  extraction subprocess has 60 seconds. There are at most four model requests,
  6,000 formatted input tokens, and 1,536 output tokens with temperature zero
  and thinking disabled. The server tokenizer counts the actual chat template;
  optional examples are removed as whole blocks if needed. Required evidence
  is never silently truncated. Cancellation propagates and does not initiate
  AI extraction.
- HTTP stays outside the sanitized extraction worker. Redirects, proxies and
  non-loopback endpoints are disallowed. The isolated server uses one Vulkan
  inference slot on the RTX 4060, an 8,192-token context, and a private local
  authentication key. Existing Ollama and system packages were not changed.
- Private diagnostics now retain the system prompt/version, selected source
  regions, word IDs, raw and validated responses, applied hints, runtime pins,
  request timings and token counts. The offline viewer escapes this content.
  All-page overlays reuse the existing renderer, quotas and retention rules.
  Capture errors mark incomplete evidence and do not invalidate a correct
  extraction. Customer responses keep their canonical fields and zero paid
  usage for local results; `local_slm` and its token usage remain internal.

The official [Spark GGUF repository](https://huggingface.co/XHToken/Spark-X2.5-4B-GGUF/tree/902d865994943ab9235670e24f01846ee06091f2)
and [llama.cpp v0.4.1 release](https://github.com/ggml-org/llama.cpp/releases/tag/v0.4.1)
are pinned by revision and SHA-256. The linked Ubuntu Vulkan artifact is build
`b10964`, commit `b29c606e28a01b1bc8c1351026a0fa6e616bf6c4`. Model and runtime
licences are Apache-2.0 and MIT respectively. Weights and binaries are stored
under ignored `var/local-slm`; no Python dependency or lockfile upgrade was
needed for this stage.

### What the real-model evaluation demonstrated

The main benchmark contains **1,148 distinct PDF hashes**: the frozen 1,021,
120 new synthetic cases, six additional public PDFs, and the extended HDFC
PDF. Additional operational PDFs and repeated performance runs are reported
separately.
The new 12 families are variations of a shared synthetic renderer, not 12
independent real-bank formats. Labels were created before PDF rendering.
`wrapped`, `reordered` and `summary_middle` were held out by complete family
before prompt development. Prompt `source-hints-v7` was frozen before their
first model evaluation; no prompt tuning followed held-out results.

| Evaluation set | Native extraction | Spark-assisted extraction | AI fallback decision | Unsupported rejection |
|---|---:|---:|---:|---:|
| Existing 1,021 PDFs | 489 | 0 | 487 | 45 |
| New 120 PDFs | 0 | 35 | 73 | 12 |
| Six additional public PDFs | 2 | 0 | 1 | 3 |
| Extended HDFC | 1 | 0 | 0 | 0 |

No external OCR/LLM provider was called: “AI” here means a routing decision,
not a completed paid extraction. All 489 previously accepted corpus documents
have identical ordered candidate fields, metadata and summaries. The seven
private digital statements retain **3,900 rows**; extended HDFC retains
**88 pages / 767 rows**, with zero model requests. The two additional public
digital layouts retain 22 exact labelled rows each. Their ledgers match, but
their printed bank/account headers differ; the benchmark labels were checked
against each PDF instead of copying the first document's metadata to both.

All 72 new positive PDFs failed the native-only baseline. Spark recovered
**35/72 (48.6%)**, totaling 210 fully labelled transactions. All **48 negative
cases** took the expected fallback or rejection route. There were **zero known
incorrect accepted results in labelled fields**. Private narration/reference
agreement with frozen output is regression evidence, not independent human
ground truth; fields marked unverified in the CSV are not counted as correct.

| New layout variation | Exact positives / 6 | Remaining reason |
|---|---:|---|
| Unfamiliar aliases | 4 | Invalid source-word ownership |
| Wrapped headings — held out | 0 | Native metadata conflict guard |
| Reordered columns — held out | 6 | None in these fixtures |
| Posting and value dates | 0 | Hints contradict the printed heading role |
| Amount with Dr/Cr | 0 | Wrong convention or missing heading words |
| Signed amount | 0 | Wrong amount convention |
| Summary before transactions | 6 | None in these fixtures |
| Summary before the last page — held out | 6 | None in these fixtures |
| No running balances | 6 | None in these fixtures |
| Sparse balances | 5 | Invalid source-word ownership |
| Changed page margins | 0 | Invalid source-word ownership |
| Cross-page narration | 2 | Invalid ownership or missing heading words |

Wrapped cases have exact transaction fields but remain rejected by the native
metadata conflict check. Those are library/metadata failures, not invented
financial values. The other unresolved cases show why source-ID constraints
and deterministic validation cannot make a small model's interpretations
universally reliable. Correct mocked hints successfully exercise posting/value
dates, Dr/Cr, signed amounts and changed margins through the shared assembler;
the real model does not reliably supply those hints yet.

The 400 Agami files still represent two principal layouts with paired digital
and scanned versions. Their known source-label/balance defects remain failures
requiring fallback. The three AyonPal fixtures retain the pre-existing raster
uncertainty fallback; their old manifest expectations are reported as route
mismatches, not new regressions. Three historical boundary PDFs were rebuilt
using previously audited regenerated hashes, with unchanged label hashes.
All other restored PDF and label hashes match the frozen manifests.

### Runtime, performance and diagnostic checks

Real Spark checks passed for three concurrent labelled documents, streamed and
whole-document cancellation, context limits, unavailable runtime, exhausted
inference/worker deadlines and local authentication. A further PDF with a
prompt-injection instruction inside the sampled heading region was rejected.
A separate four-page statement retained exact extraction when its printed
summary preceded the last two pages.
Mocked tests cover invented IDs, swapped debit/credit hints, partial labels,
conflicting totals, omitted net-zero transactions, lost dates, account changes,
malformed/truncated server responses, source mutation and rotated coordinates.

Alternating before/after runs, three of each on this laptop:

| Native case | Baseline median | Current median | Change |
|---|---:|---:|---:|
| HDFC, 88 pages / 767 rows | 19.52 s | 19.64 s | +0.6% |
| 500-page boundary / 500 rows | 7.81 s | 7.90 s | +1.2% |
| 10,000-record boundary | 45.64 s | 45.64 s | <0.1% |

No measured native regression exceeded 20%. Native worker memory also remained
essentially unchanged, reaching about 228 MiB on the 10,000-record boundary.
These are local benchmark measurements, not production throughput guarantees.

After restarting the isolated server, startup took 12.7 seconds. The first
six-row assisted document took 27.3 seconds; subsequent runs took 8.88 and
8.90 seconds, including the unsuccessful native attempts. OS and Vulkan shader
caches were not cleared. Each successful example used two model requests with
5,514 input and 363 output tokens. The extraction coordinator/worker used about
73 MiB; the separate server peaked near 2.55 GiB resident memory and settled
near 1.12 GiB. Total observed GPU use was 3,161 MiB, including desktop use.

Rendering is measured separately: about 1.6–1.8 seconds for two-page assisted
examples, 23.0 seconds for HDFC, and 95.6 seconds at 500 pages. HDFC has all
88 original and 88 annotated pages; the boundary has all 500 original and
500 annotated pages, within the separate 120-second rendering allowance.
HDFC pages 1, 54 and 88 and the cross-page continuation overlay were visually
inspected. Successful and rejected assisted bundles include source IDs,
guidance and all-page evidence. Existing tests exercise expiry, quotas,
cancellation retention, concurrent bundles, deletion scope and HTML escaping.

Verification: **709 pytest tests passed** against explicitly disposable local
PostgreSQL with external connections blocked; Ruff passed; frontend lint,
all 10 frontend test files and production build passed. Startup JavaScript is
420.39 kB / 139.31 kB gzip. No deployment, Git push, saved-statement reprocessing
or database migration was performed.
The experimental model server was stopped after testing, and the disposable
test database was removed. The verified runtime and weights remain installed.

### Reproduce locally

Run from the repository root. The flag remains off; benchmark `--slm-url` is
an explicit evaluation override and does not enable production processing.

```sh
python3 scripts/local_slm_runtime.py install
python3 scripts/local_slm_runtime.py start
PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/generate_slm_cases.py --output var/slm-evaluation/generated
PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/benchmark_statements.py run --manifest var/slm-evaluation/generated/manifest.json --output var/slm-evaluation/recheck.jsonl --workers 1 --slm-url http://127.0.0.1:18081
PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/check_local_slm_runtime.py --pdf var/slm-evaluation/generated/slm-aliases-00.pdf --gold var/slm-evaluation/generated/slm-aliases-00.gold.json
PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/benchmark_statements.py debug --path var/slm-evaluation/generated/slm-aliases-00.pdf --output var/slm-evaluation/example --slm-url http://127.0.0.1:18081
python3 scripts/local_slm_runtime.py stop
```

`scripts/restore_statement_corpus.py --private-inventory <authorised-inventory>`
rebinds the frozen corpus to verified local sources and regenerates synthetic
PDFs. If the public cache is absent, `--download` uses the existing bounded
downloader and pinned public source URLs. Private originals and their original
coordinate inventory must be supplied locally; they are never downloaded or
committed. Raw evaluation artifacts live under `var/slm-evaluation`.

## Dynamic native-PDF extraction — 19 September 2026

This follow-up fixes observed layout failures in the shared native-text parser.
Production extraction does not select bank templates or statement-specific
column coordinates. It uses printed heading semantics, word positions, row
borders and exact financial evidence. No new dependency or extraction service
was added. The four existing local attempts and whole-document AI fallback
remain in place.

### What changed and why

- Headings are assembled from nearby words and wrapped lines, then checked as
  semantic spans. Body alignment refines column boundaries. This handles wider
  heading spacing, reordered fields, changing margins, and labels such as Memo,
  Money In/Out and Available Balance through the shared alias vocabulary.
- Posting/transaction dates take priority over value dates; a sole value-date
  column remains supported. Heading recognition no longer consumes neighbouring
  headings through loose substring matches. A regression verifies a posting
  date that differs from its value date: correct balances alone cannot prove
  the selected date is correct.
- For an explicitly ordered `Date / Description / Amount(Dr/Cr) / Balance`
  header, a flowing row can have no fixed amount x-coordinate. The parser
  identifies a unique date prefix and signed amount/balance suffix, retaining
  all intervening narration. Ambiguous signs, malformed numbers and ambiguous
  suffix ownership still fail. These rows use the same assembler and Decimal
  reconciliation as ordinary tables; diagnostics record their actual field
  rectangles instead of inventing fixed full-page columns.
- A uniquely dated ruled cell owns narration above a vertically centred date.
  On the first row of a continuation page, ambiguous ownership still causes
  fallback. The continuation test now has a real separating border; its old
  ambiguous form has a separate rejection test. It is unsafe to assign text to
  either row merely because the amounts reconcile.
- Equal-ranked header candidates no longer compare Python dictionaries and
  raise a TypeError. Conflicting equal-ranked geometries reject explicitly.
- The date-token matcher uses the existing real month-name vocabulary. It no
  longer mistakes `Period 01-03` for a named-month date and loses the first
  date of a printed period.

No financial value is corrected to force agreement. Duplicate multiplicity,
physical row order, source evidence, signed reversals, complete page coverage,
and independent monetary checks for absent balances remain required.

### Demonstrated gain and preserved behaviour

The public Dhrumil flowing-lines PDF previously returned no transactions across
the local attempts. It now extracts **22 ordered transactions locally**, with
exact labelled dates, narration, direction, amounts and balances. Its bank,
account, printed period, opening and closing balances also match the source.
The companion table PDF already worked; it is not counted as a new rescue.
Both layouts contain the same transaction sequence. References and unprinted
totals/counts are unverified rather than assumed correct.

The seven previously accepted private digital PDFs retain **3,900 rows**.
`newhdfc.pdf` retains **88 pages / 767 rows**, including the negative-debit
reversal evidence. Ordered financial fields, narration and references agree
with the frozen prior outputs, with whitespace-only normalisation for wrapped
text. This proves regression agreement, not independent human accuracy for
all private fields. No OCR or AI provider was used for these checks.

Twenty-four additional generated PDF permutations cover borders, margins,
wrapped headings, column orders, references, multiline narration, alignment
and monetary modes. Smaller geometry/unit tests are not counted as additional
bank layouts or corpus documents.

### Corpus results and remaining limitations

The frozen 1,021-document corpus produced **489 local extractions, 487 fallback
decisions and 45 unsupported-document rejections**, with **zero known incorrect
accepted results in labelled fields**. No paid provider ran on fallback cases.

| Source | PDFs | Local | Fallback | Reject |
|---|---:|---:|---:|---:|
| Authorised private PDFs | 10 | 7 | 3 | 0 |
| Agami digital PDFs | 200 | 0 | 200 | 0 |
| Agami scanned counterparts | 200 | 0 | 200 | 0 |
| Existing independent public fixtures | 8 | 0 | 3 | 5 |
| Generated positive/negative cases | 600 | 480 | 80 | 40 |
| Boundary and mixed-content cases | 3 | 2 | 1 | 0 |

These aggregate routes are unchanged from the earlier corpus. The new public
flowing-row rescue is outside that frozen corpus. Six additional public
downloads were tested separately: two Dhrumil digital layouts accepted, one
scan requested fallback, and three international examples rejected for
unsupported currency. The private extended HDFC and 24 generated layout
permutations are also reported separately; they do not inflate real-bank
coverage. The historical held-out split is retained, but repeated examination
means this run is regression evaluation, not a fresh blind accuracy estimate.

The Agami digital source documents themselves have inconsistent printed
balances. An independent PDF-word audit, using neither publisher JSON nor the
production parser, found **3,899 adjacent printed-balance mismatches across all
200 PDFs** and 277 blank-amount rows marked FAILED. Its 27,893 cumulative mismatch
positions include propagated drift and must not be counted as independent
defects. The dataset represents two layouts and 200 digital/scanned identities.
Relaxing reconciliation to accept it would hide source errors.

All three AyonPal fixtures still miss their frozen local-route expectation.
They contain native text plus unfamiliar raster backgrounds across the table.
Without OCR or other evidence, native text alone cannot prove that such images
contain no additional rows. Astra also has an unresolved overlapping final-row
amount in the source rendering. These remain explicit limitations, not claimed
successful extractions. The pre-existing two visually audited floral-image
hash exceptions remain unchanged; they identify artwork, not bank-field
templates. There is no general guarantee for arbitrary decorative raster
content, and this work does not establish 99% real-world coverage.

The reconstructed corpus keeps all original source hashes except three
regenerated boundary PDFs, whose new and previous hashes are recorded in the
summary. Private source bindings and raw results remain outside Git. No
private financial rows are included in the committed result CSV.

### Results, diagnostics and reproduction

- [Per-document routes, field scores and attempt timings](DYNAMIC_EXTRACTION_RESULTS.csv)
- [Run summary, source hashes, reconstruction notes and verification](DYNAMIC_EXTRACTION_SUMMARY.json)
- [Independent printed-source audit](DYNAMIC_SOURCE_AUDIT.json)
- [Source-label caveats](PUBLIC_STATEMENT_LABEL_AUDIT.md)
- [414 downloaded public PDFs and testing guide](public-bank-statements/index.html)
- [Flowing-row source images, word coordinates and annotated fields](dynamic-extraction-examples/flowing/.processing-diagnostics/76efd57c-d4d8-43c2-94f9-7d45071c44a0/25c766bf449c4a5992c2db39f0302d53/index.html)

The flowing-row overlay was visually inspected: each of the 22 transactions
owns its printed words, purple financial boxes move with narration length,
opening/closing balances are green and metadata is excluded. Diagnostics are
private and ignored by Git. The earlier all-page HDFC and boundary diagnostics
below remain available subject to their configured seven-day retention.

```bash
PYTHON_DOTENV_DISABLED=1 UV_CACHE_DIR=/tmp/accounting-uv-cache \
  uv run --frozen python scripts/benchmark_statements.py run \
  --manifest /tmp/accounting-dynamic-manifest.json \
  --output /tmp/accounting-dynamic-corpus.jsonl --workers 4

PYTHON_DOTENV_DISABLED=1 UV_CACHE_DIR=/tmp/accounting-uv-cache \
  uv run --frozen python scripts/audit_public_statement_sources.py

PYTHON_DOTENV_DISABLED=1 UV_CACHE_DIR=/tmp/accounting-uv-cache \
  uv run --frozen python scripts/benchmark_statements.py debug \
  --path Docs/public-bank-statements/03-independent-indian-samples/dhrumil-sample_bank_b_lines.pdf \
  --output /tmp/flowing-debug --page 1
```

The local resolved manifest above exists in this workspace. For a fresh checkout,
reconstruct sources from `scripts/fixtures/statement_corpus_manifest.json` and
the benchmark downloader/generator, then bind authorised private paths. Missing
private inputs must be reported as unavailable rather than silently omitted.

The corpus run used a frozen parser snapshot. After the final month-token fix,
metadata was compared with both native readers across all 1,021 PDFs: 2,041
comparisons completed, with one pdfplumber source-geometry error on an
unsupported international fixture. All six documents with changed period
metadata and that error case were rerun through the complete coordinator;
routes and ordered private transaction fields stayed unchanged. The extended
HDFC was also rerun with the final code and accepted all 767 rows in 19.66 s.

Final checks: **666 backend tests passed** in 134.06 s against disposable
PostgreSQL 17; Ruff and `git diff --check` passed. Frontend lint, all 10 test
files, production build and bundle limits passed. Startup JavaScript remains
420.39 kB / 139.31 kB gzip. Test fixtures block external connections, dotenv was
disabled, and the benchmark workers exclude provider/database credentials.
The disposable database was removed after testing.

Three-run alternating medians, diagnostics disabled:

| Case | Before | After | Change | After peak RSS median |
|---|---:|---:|---:|---:|
| Private 12-row statement | 589.49 ms | 626.86 ms | +6.34% | 80,272 KiB |
| Private 128-row statement | 3,282.69 ms | 3,385.27 ms | +3.12% | 82,944 KiB |
| 500 pages / 500 rows | 7,817.90 ms | 7,798.05 ms | -0.25% | 101,672 KiB |
| 500 pages / 10,000 rows | 45,687.92 ms | 46,558.47 ms | +1.91% | 233,604 KiB |
| Public flowing rows | 1,318.78 ms, fallback | 520.12 ms, 22 accepted | Different outcome | 78,436 KiB |

These are measurements on this machine, not production throughput guarantees.
None of the comparable accepted cases exceeded the 20% regression threshold.
The refreshed one-page flowing diagnostic bundle completed in 1.46 s; its
manifest records 0.54 s for local extraction and 0.33 s for rendering. Remaining
wall time includes capture/orchestration. The larger diagnostic overhead
measurements in the prior implementation section were not repeated for this
layout change.

No database migration, automatic reprocessing, deployment or Git push is included.



## Reversal totals and review status — 19 September 2026

The extended `newhdfc.pdf` has one **negative debit of ₹94.93**, on page 54,
dated 28 July 2026 (transaction 474). The parser correctly represents that as
a positive credit, but the legacy validation report described the translated
entry totals as extracted PDF totals and displayed an unqualified `PASSED OK`.
This was a reporting defect: the net balance reconciled, while the displayed
gross debit/credit totals did not match the printed columns.

| Basis | Debits | Credits | Closing balance |
|---|---:|---:|---:|
| Printed PDF, page 88 | ₹6,54,993.02 | ₹6,79,427.00 | ₹24,433.98 |
| Positive accounting entries | ₹6,55,087.95 | ₹6,79,521.93 | ₹24,433.98 |

Both entry totals exceed the corresponding signed source-column totals by
₹94.93. No amount is changed to force reconciliation. The worker already
validates the printed sign, original column, source rectangle and independent
printed totals before accepting this representation.

New imports now retain actual printed values in `extracted_summary` and the
verified translation in `normalized_summary`. Successful reversal statements
receive `RECONCILED`, displayed as **Reconciled with reversals**. Review labels
the entry totals explicitly and separately displays the PDF totals and the
reason for their difference. Existing reports with retained source evidence
get the same explanation without reimporting. Statement details prefill the
printed values. A failed or partial result never receives the reconciled label.

Rechecking uses the same summary translation as extraction and retains source
provenance. It reuses reversal evidence only when the complete ordered sequence
of dates, directions, Decimal amounts, balances and source pages still matches
the original import. Ledger, narration and voucher classification changes do
not change cash direction or invalidate that proof. Missing, duplicated,
reordered or financially changed entries fail the evidence check and remain
flagged for review. Legacy reports that already lost their source-summary
evidence also require review/reimport; no printed summary is invented.
Supplied reversal totals and printed balance anchors are compared exactly,
including one-paisa differences. Moving opening and closing balances together
cannot hide their disagreement with the printed transaction balances.

The full public import function was rerun on all **88 pages / 767 transactions**:
zero AI calls, zero OCR pages, zero unresolved balance mismatches, and
`RECONCILED`. Repeated checks preserve the same printed totals; deliberately
changing the printed debit total by ₹0.01 produces `FAILED`. The run took
18.914 seconds with diagnostic rendering disabled for this financial check.
Source images of pages 54 and 88 were visually checked. Private verification
output is at `/tmp/hdfc-reversal-verification.json`; it is not committed.

Regression coverage is in `tests/test_reversal_review.py`,
`tests/test_statement_reversals.py` and
`Frontend/tests/statementValidation.test.js`, including a real disposable
PostgreSQL save/recheck with unchanged financial rows and retained ledger edits.
Final checks: Ruff and `git diff --check` pass; **610 backend tests pass** against
disposable PostgreSQL (136.81 seconds), and frontend lint, all **10 test files**,
the production build and bundle limits pass. Startup JavaScript remains
420.39 kB (139.31 kB gzip).
This follow-up changes reporting and review validation, not extraction geometry
or transaction assembly. The 1,021-case corpus figures below remain the prior
corpus run; that corpus was not rerun for this change. No database migration,
saved-statement reprocessing, live Tally, paid provider call, deployment or push
is included.

## Inspectable extraction — 19 September 2026

The upload workflow now tries **four local readers before whole-document AI**.
The existing parser remains first and returns immediately when its complete
candidate passes the shared financial and source-evidence contract. A failed
candidate now triggers recovery even when the first reader found a table:

1. Existing pdfplumber ruled/text/header detection.
2. Forced pdfplumber text-aligned tables.
3. Columns inferred directly from native words and headings.
4. Independent PyMuPDF native words and geometry, without opening pdfplumber.

All four share the transaction assembler and exact Decimal validation. Recovery
compares every valid complete candidate, preserving ordered duplicate rows,
dates, money, balances, narration, references, account metadata and signed
reversal evidence. Only Unicode representation and whitespace are normalised.
Conflicts send the whole document to AI; no rows or amounts are merged or voted
on. Unsupported accounts/currencies/cards remain explicit rejections. Scans
and uncertain mixed content keep the existing AI route. OpenDataLoader retains
its existing role in preparing AI input.

`accounting/local_recovery.py` owns sequencing and subprocess lifetimes;
`accounting/local_contract.py` holds the existing worker contract in a pure
module shared with benchmarks. Per-attempt time is capped at 60 seconds, with
180 seconds aggregate. Timeouts, cancellation and skipped methods are recorded.
The worker environment excludes provider/database credentials and disables
`.env` loading. OCR remains disabled by default. No new production dependency,
service, database migration or runtime multi-agent system was introduced.

### Automatic private evidence

Every PDF entering extraction gets a generated bundle under
`DOCS_DIR/.processing-diagnostics/<job-uuid>/<source-uuid>/`. Open its
`index.html` directly; no server, external asset, script or network request is
needed. The viewer escapes document text and has a restrictive content policy.

- Source PNGs and image-region preflight overlays cover every source page,
  including pages skipped by a failed parser.
- Each attempted method retains page JSONL traces, actual words/coordinates/
  reading order, readable text, classification events, candidate JSON,
  validation reasons, elapsed time and the final route.
- Each page has a PNG of parsed structure and a separate HTML/SVG word-box view
  over the same source PNG. Vector word boxes avoid rendering and storing a
  duplicate bitmap. Orange marks tables; purple marks columns; blue marks
  transactions/continuations; green marks summaries; grey marks excluded text;
  red marks unresolved content. Inferred geometry is identified in the trace.
- Transaction IDs persist across page fragments; continuation links point back
  to their owning page. Scanned pages show image regions and routing reasons,
  without invented word or transaction boxes.
- Existing AI page markdown and available OpenDataLoader geometry are retained
  with provider provenance. Diagnostic capture does not make additional API
  calls. Paths and raw traces are never added to customer responses.

Rendering runs in a separate killable process with its own **120-second total
budget**, outside extraction time. Images are lossless PNGs with a longest side
of at most 2,000 pixels. Capture failures leave an incomplete marker and a safe
operational log; they do not invalidate correct transactions. Source images
are captured before extraction, so failed imports retain available evidence.

Defaults are enabled in every environment, seven-day retention, 1 GiB per
bundle and 10 GiB for the diagnostic root. Settings may reduce these limits.
Private bundle roots/files use 0700/0600 modes. Generated path components,
symlink checks, atomic manifests and a cross-process quota lock protect writes.
Expired successful/failed/rejected/cancelled bundles are swept hourly by the
existing maintenance worker. Authorised statement/company deletion removes only
associated evidence. Batch outcome and safe failure codes are recorded separately
from extraction success; cancellation after a committed import preserves its
source PDF. Bundles are excluded from Git and public file serving.

### Safety fixes and deliberate limits

The broader readers exposed several issues which are now covered by regression
checks: transaction-like rows outside detected table borders, bare currency or
Dr/Cr markers causing empty-string indexing, and a scanned page returning no
OCR words being treated as empty. Native prefixes do not hide later raster
transactions merely because the visible rows reconcile.

Strong printed summary tables also require unambiguous ownership of their
numeric values. Misaligned or unclaimed values cause fallback even when the
transactions reconcile. This uses the existing metadata parser and shared
financial checks; it does not guess summary columns from their positions.
Currency labels are distinguished from merchant prose such as “Foreign
Currency Markup”; explicit non-INR account currency still rejects.

Image area alone does not classify scans. Uniform backgrounds are accepted only
with usable native financial text and compatible paint order. Explicit
end-of-statement/disclosure/contact-footer boundaries keep footer artwork out
of the transaction body. Two floral background assets in the authorised corpus
were rendered and visually audited; **exact decoded-pixel plus alpha hashes**
identify those assets. These are narrow, reviewed artwork exceptions, not bank
field templates or a general classifier for decorative images. Unknown
non-uniform raster content still falls back. Adding an arbitrary background
cannot inherit the audited exception, and opaque images painted over native
text remain unsafe. Decorative-background coverage is therefore incomplete.

### Verified examples and overhead

`newhdfc.pdf` still imports all **88 pages / 767 transactions**, including signed
reversal evidence, with **PASSED OK**, zero OCR pages and zero AI usage. The
original seven digital PDFs retain **3,900 rows**. Ordered date, amount,
direction, balance, narration and reference all match the frozen parser output
for those seven and the extended HDFC statement. This is regression agreement;
full independent human labels for private narration/reference are unavailable.

Final HDFC diagnostic capture took **47.34 s total**: 20.80 s local extraction
with traces and 25.80 s rendering. Earlier complete runs took 45.81–50.29 s.
The complete bundle has 264 PNGs, 88 vector word-box views and 88.94 MiB on disk.
The renderer peaked at 139.51 MiB RSS.
Pages 1, 54 and 88 were visually inspected against the source, including the
negative debit on page 54.

The 500-page / 10,000-record boundary completed locally with zero AI/OCR calls:
**55.05 s extraction, 114.29 s diagnostics, 170.69 s total**, 1,500 PNGs and 500
word-box views, 335.51 MiB; peak renderer RSS was 172.95 MiB. An earlier
optimised run completed in 153.10 s total with 98.20 s rendering; concurrent
corpus work affects these local observations. All source/attempt pages were captured within the
separate render budget. Its existing application validation label is `PARTIAL`
because the fixture has no independent printed closing summary; all labelled
transaction fields are exact. Initial diagnostic implementations hit the
120-second cap; batching rectangle drawing, reusing image-free preflight PNGs
and using vector word boxes resolved that measured regression. Automatic
capture still adds substantial latency and disk use; this is an explicit
tradeoff of the requested always-on default, not a claim of production speed.

Three-run extraction medians, measured serially with diagnostics disabled:

| Private regression case | Frozen existing reader | Current coordinator | Change |
|---|---:|---:|---:|
| doc02, 12 rows | 439.73 ms | 593.42 ms | +34.95% |
| doc05, 2,226 rows | 25,875.49 ms | 28,462.71 ms | +10.00% |
| doc07, 128 rows | 3,059.93 ms | 3,288.38 ms | +7.47% |

The short case exceeds the 20% investigation threshold. Running the current
existing reader directly gives a 470.14 ms median, about 6.9% above baseline;
approximately 123 ms of the measured coordinator run is additional process
startup/orchestration. Isolation provides enforceable timeouts and cancellation.
Current worker memory medians are 80,408 / 136,056 / 83,212 KiB respectively,
versus 78,668 / 135,000 / 82,568 KiB in the baseline. These small local samples
describe this machine, not production throughput.

Private runtime examples, automatically eligible for seven-day expiry:

- [HDFC: all 88 pages, words and transaction overlays](.processing-diagnostics/6d19f327-f81d-4252-a5e9-347159770a98/015accdc95ba4381b66c7f99dad7ffea/index.html)
- [500-page / 10,000-record evidence](.processing-diagnostics/e77c6969-bd6f-4b73-aa9a-b9675a1cc6b0/3d52a20f9db143798dbe13db9cd026a4/index.html)

The separate [CLI recovery example](/tmp/accounting-recovery-example-fixed/.processing-diagnostics/c471b8a3-911a-4ae7-8768-669463aeafac/5bad6dd099b144cdab4415e8bebf37a3/index.html)
shows the existing reader rejecting and the other three agreeing on two rows.
Each retains its own 37 actual words and parser events. This explicit `/tmp`
debug output is outside the application's scheduled retention sweep.

Source/annotated PNGs were visually inspected. Static checks found no missing
local targets or external asset links in the 178 HDFC and 1,002 boundary HTML
files, and no group/world-readable bundle files. The embedded browser's local
file policy blocked interactive preview; browser rendering is therefore not
claimed as verified.

### Corpus rerun and remaining failures

The reconstructed main corpus contains **1,021 PDFs**: 10 authorised private,
400 Agami, eight additional public fixtures, 600 generated cases and three
boundary cases. `newhdfc.pdf` is one additional regression, reported separately.
All 408 public PDFs were restored from pinned source revisions; their cache is
about 1.44 GB. Counts still represent two principal Agami layouts, not 400
independent bank formats. Previously held-out identities retain their manifest
split but are now regression cases, not a new blind evaluation.

| Source | PDFs | Local extraction | AI fallback | Unsupported rejection |
|---|---:|---:|---:|---:|
| Authorised private | 10 | 7 | 3 | 0 |
| Agami digital | 200 | 0 | 200 | 0 |
| Agami scanned | 200 | 0 | 200 | 0 |
| Additional public fixtures | 8 | 0 | 3 | 5 |
| Generated positive/negative cases | 600 | 480 | 80 | 40 |
| Boundary cases | 3 | 2 | 1 | 0 |
| **Main total** | **1,021** | **489** | **487** | **45** |
| Extended HDFC, outside main total | 1 | 1 | 0 | 0 |

There are **zero known incorrect accepted results in labelled fields**. All
480 generated positives and both digital boundary cases have exact ordered
date, direction, amount, balance, narration and reference matches; all 120
generated negatives follow their expected routes. Main local acceptance is
unchanged from the previous corpus run. Recovery gains are demonstrated by
new focused PDF fixtures: a misleading footer grid defeats the existing
reader, while each of the three independent recovery methods extracts the
two exact source transactions. An ambiguous financial footer variant rejects.
These fixtures are not counted again in the 1,021-document corpus.

The three AyonPal layouts still fall back despite an expected local route.
The Agami digital documents remain fallbacks: supplied/printed financial
inconsistencies, zero-value rows and unresolved geometry prevent safe acceptance.
Their external labels are known to contain defects; a fallback is not successful
extraction. Five international bank/card fixtures reject as unsupported. During
the rerun, two initially misrouted international fixtures and three Agami
merchant-text currency false positives were corrected and individually rerun
through the actual coordinator before the final results were assembled.

Private fields without independent labels remain explicitly unverified in the
CSV, despite exact agreement with the frozen parser. Unlabelled metadata is
also unverified. The report makes no 99% coverage claim. Per-attempt statuses,
timings, reasons, labelled comparisons and remaining wrong-route IDs are in
the accompanying CSV/JSON artifacts; no paid extraction was used.

### Final checks

- `uv run --frozen ruff check .`: passed; `git diff --check`: passed.
- Full `uv run --frozen pytest`: **590 passed**, 137.31 seconds, against an
  explicitly disposable local PostgreSQL 17 container. The container was
  stopped after testing. Test connections to external services fail closed;
  provider code paths are mocked, and corpus workers do not inherit credentials.
- Frontend `npm run lint`, `npm test` (**9 passed**) and `npm run build`: passed.
  Startup JavaScript remains 420.39 kB / 139.32 kB gzip; no frontend changes
  were required for private diagnostics.
- Focused checks cover conflicting candidates, duplicate multiplicity,
  missing/unowned rows, malformed summaries, independent PyMuPDF recovery,
  continuation and rotated evidence, hidden raster transactions, renderer
  timeout/cancellation, quotas, concurrent writes/deletion, seven-day expiry,
  failed-upload retention, authorised deletion and HTML/path escaping.
  A failed page retains its actual words/reason while subsequent pages are
  explicitly marked skipped. Offline debug viewers also have a regression
  check for actual word/event evidence, not just image-file existence.

No production database, live Tally, paid OCR/LLM request, deployment or Git push
was used for this delivery.

### Reproduce

```bash
PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/benchmark_statements.py \
  debug --path /absolute/path/statement.pdf --output /tmp/statement-debug

PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/benchmark_statements.py \
  download --public

PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/generate_statement_cases.py \
  --output /tmp/accounting-statement-corpus/generated --boundaries

PYTHON_DOTENV_DISABLED=1 uv run --frozen python scripts/benchmark_statements.py \
  run --public \
  --manifest /tmp/accounting-statement-corpus/generated/manifest.json \
  --manifest /tmp/accounting-statement-corpus/generated/boundaries.json \
  --workers 4 --output /tmp/statement-results.jsonl
```

The commands above cover the 1,011 public/generated cases. Add another
`--manifest /absolute/path/private-manifest.json` containing the ten authorised
private bindings to reproduce the full 1,021. Private paths in the committed
inventory are intentionally redacted. Use freshly generated manifests for
regenerated boundary PDFs; the historical inventory retains its original hashes.
`--single-strategy existing|text-tables|header-geometry|pymupdf` isolates a reader;
`--trace-root` saves traces during corpus runs; `--parser-root` compares a frozen
checkout. See the compact current [per-document results](INSPECTABLE_CORPUS_RESULTS.csv)
and [summary](INSPECTABLE_CORPUS_SUMMARY.json). Full evidence and downloaded PDFs
remain private and outside Git.

The earlier sections below are historical snapshots of the initial expansion
and HDFC fix, not independent new holdouts or current diagnostic timings.

## Result — 15 September 2026

Implemented and evaluated **1,021 unique PDFs / 4,497 pages**. The current run
accepts 489 locally, sends 487 to the existing AI fallback, and rejects 45
unsupported documents. **No accepted document has a known mismatch in its
labelled fields.** This is a regression result, not a claim of 99% bank-format
coverage or complete verification of unlabelled fields.

The original seven digital PDFs still produce their **3,900 ordered financial
rows**. All **480 valid generated PDFs** match their five source transactions
exactly for date, amount, direction, nullable balance, narration and reference.
All **120 negative generated PDFs** take their specified fallback/rejection
route. The 500-page/500-record and 500-page/10,000-record cases also pass exact
six-field scoring. One mixed digital/scanned boundary PDF goes to AI.

The three additional Indian fictional-bank layouts remain conservative
fallbacks. None of the 200 Agami digital documents is accepted: their supplied
source labels contain balance inconsistencies or zero-value financial rows.
Two representative PDFs were inspected to verify that printed source errors
really exist. Source defects and parser limitations are recorded separately;
AI fallback is **not** counted as successful extraction.

The default remains `BANK_EXTRACTION_STRATEGY=library_first` and
`BANK_LOCAL_OCR_ENABLED=false`. No OCR, LLM, paid API, production database or
live Tally calls were used in this corpus run. This change is not deployed or
pushed to Git.

## Workflow and implementation

The workflow is **read page → identify columns → classify content → assemble
transactions → validate the document**. `accounting/local_statement.py` owns
assembly; `accounting/statement_layout.py` owns generic geometry;
`accounting/statement_fields.py` owns strict date/money parsing. No bank-template
registry, extraction service, new dependency or production agent system was
introduced in this expansion. Three development subagents handled bounded
corpus, generator, field-normalisation and review work.

These safeguards are needed because a reconciled balance alone cannot prove
that a narration, reference, hidden column or page was read correctly:

- **Text and geometry:** PyMuPDF preflights every page; pdfplumber reads actual
  text, drawn cells and inferred columns. Duplicate overprinted glyphs are
  removed by position without deduplicating transactions. A spatial precheck
  avoids pdfplumber's quadratic deduplication work on ordinary pages. Whole-page
  rotations are normalised in memory and evidence rectangles map back to the
  original displayed PDF. Clearly identifiable, oversized diagonal watermarks
  are separated; uncertain diagonal text rejects the local candidate.
- **Headers and tables:** each new heading rebuilds the layout. Supported
  arrangements include ruled, borderless, header-only, wrapped headings,
  changed margins, reordered columns and multiple same-account tables. Empty
  headings created by text-table inference are merged into the preceding
  narration/reference column. An unknown populated column is unresolved;
  only explicitly recognised auxiliary columns such as serial number and
  channel may be omitted from the canonical transaction schema.
- **Content ownership:** table bounds, date anchors, physical row boundaries,
  line spacing and semantic columns determine ownership. Known summary/footer
  forms are classified separately. Repeated merchant text in transaction cells
  is retained. Detached text, unknown financial cells and unresolved dates
  cause fallback. Generic footer recognition remains conservative and is not
  a universal natural-language classifier.
- **One pending transaction:** completed rows are finalised as the page is read.
  Only the last transaction can own a subsequent continuation. Narration and
  reference fragments may span lines/pages; an incomplete financial row can
  finish on the next compatible page. A headerless continuation must touch the
  drawn table edges on both pages. Repeated headings or matched drawn geometry
  support continuation-only pages. Conflicting cells, a new date with an
  incomplete predecessor, and incomplete EOF all cause fallback. Every
  accepted fragment retains its page and source rectangle.
- **Dates:** Indian day-first interpretation remains the default. Supported
  forms include timestamps, month names, split tokens and explicit ditto marks.
  Posting/transaction date takes precedence over value date; value date is used
  alone only when necessary. A missing year needs a uniquely resolving printed
  period. Blank dates without explicit evidence are not copied from a prior row.
- **Money:** separate debit/credit, amount plus Dr/Cr and explicitly signed
  amounts are supported. Strict Decimal parsing handles Indian grouping,
  INR/Rs./₹, supported signs and debit balances. Conflicting signs/directions,
  malformed grouping, exponent notation, non-finite values and excess precision
  reject the local candidate. No local amount autocorrection occurs.
- **Reconciliation:** `AI/statement_math_validator.py:reconcile_balances` is the
  shared pure implementation. It accumulates amounts between sparse printed
  balance anchors. A blank balance remains `null`. Without running balances,
  both debit/credit totals or an independent printed opening-to-closing equation
  must match. Unanchored edges require independent monetary evidence. Counts
  are not silently interpreted as monetary totals. Local checks use zero
  tolerance; the existing AI validator retains its configured tolerance and
  only corrects eligible single-row spans on its own route.
- **Order:** try physical order, then its complete reversal if reconciliation
  establishes that order. Never sort by date to manufacture reconciliation or
  guess the order of same-day entries.
- **Scope:** explicit account/currency changes, foreign currency units in
  statement metadata, and credit-card statements are actionable rejections.
  Other uncertain digital documents and scanned/mixed PDFs take the existing
  whole-document AI fallback. Partial local rows are never combined with AI rows.

The local worker boundary accepts explicitly absent balances and additive
internal diagnostics. Existing endpoints, canonical fields, database schema,
company/firm authorisation, source storage, audit events, optimistic revisions,
posting idempotency and transaction identity definitions remain unchanged.
There is no automatic reprocessing of saved statements. As before, extraction
route differences in bank name or narration can produce different existing
identity hashes; this work does not solve cross-route deduplication.

Runtime diagnostics stay internal. `--debug` records table bounds, transaction
and continuation rectangles, summaries, unresolved content and metadata/footer
classification. The customer still receives processing/review messages and
an actionable unsupported-document error. The worker inherits the application's
environment in production; its timeout isolates cancellation, not security.
Benchmark subprocesses explicitly strip provider/database credentials.

## Corpus, provenance and held-out evaluation

| Corpus | PDFs | Independent statement identities | Local | AI fallback | Reject |
|---|---:|---:|---:|---:|---:|
| Authorised private corpus | 10 | 10 | 7 | 3 | 0 |
| Agami digital | 200 | 200, paired with scans | 0 | 200 | 0 |
| Agami scanned | 200 | same 200 identities | 0 | 200 | 0 |
| AyonPal fictional Indian samples | 3 | 3 | 0 | 3 | 0 |
| Bankstatemently international samples | 5 | 5 | 0 | 0 | 5 |
| Generated positives | 480 | 480 | 480 | 0 | 0 |
| Generated negatives | 120 | 120 | 0 | 80 | 40 |
| Extra boundaries | 3 | 2 grouped boundary workloads | 2 | 1 | 0 |
| **Total** | **1,021** | **820 grouped identities** | **489** | **487** | **45** |

There are **1,021 distinct PDF hashes**, no missing downloads and 1,375,954,888
PDF bytes (about 1.28 GiB). The cache stayed within the initial 2 GiB budget.
Downloads have bounded concurrency, a 25 MiB per-file limit, resumable partial
files, response-length/range validation and content/hash inventory checks.
PDFs, rendered images, private reference data and full extraction results stay
outside Git. The committed manifest records hashes, source revisions/licences,
classification, purpose, labels and expected route; compact results contain
case IDs and metrics without private transaction text.

**Document count is not layout count.** Agami represents two principal layouts
with 200 paired digital/scanned identities. The additional fixtures contribute
three fictional Indian and five international layouts. The generator exercises
30 positive and 12 negative scenario families. These permutations and the
manifest's 64 grouping labels are not 64 independently observed bank formats.

Forty of the 200 Agami identities (both renderings together) and exactly 120
of 600 generated identities were frozen for evaluation. Whole generated
families `borderless`, `amount_drcr` and `yearless_period`, plus all eight MIT
fixtures, were held out. Development contained 800 PDFs; the first held-out
run contained 211, with the 10 private baseline documents separate.

The first held-out run had no incorrect accepted results and four routing
misses: the three AyonPal image-heavy digital files and one foreign document
whose later metadata geometry error obscured the rejection. A generic early
scope rejection fixed the latter. The three AyonPal misses remain reported.
Final reruns are regression evaluations after these observations; they must
not be presented as another untouched holdout. No labels were weakened to
make a failing extraction pass.

Sources and label inspection:

- [AgamiAI Indian Bank Statements](https://huggingface.co/datasets/AgamiAI/Indian-Bank-Statements), pinned revision `e921370fcd61cdeeb25a55fa34e476dfabf18be8`, Apache-2.0.
- [AyonPal samples](https://github.com/AyonPal/bank-statement-pdf-parser/tree/c781b5fd41126dedc124dd9e5bc80016038bea5b/samples), MIT, 54 published rows independently cross-checked against the PDFs.
- [Bankstatemently released basic fixtures](https://github.com/bankstatemently/bank-statement-parsing-benchmark/tree/dd6803b3e9e4d827a54ebbdbb3bee801dade5547/datasets/basic), MIT, route-only labels for five unsupported documents.
- [Public label audit](PUBLIC_STATEMENT_LABEL_AUDIT.md), [source manifest](../scripts/fixtures/public_statement_sources.json) and [retained notices](../scripts/fixtures/THIRD_PARTY_NOTICES.md).

## Accuracy and coverage gains

The frozen pre-change parser was rerun on exactly the same 600 generated PDFs.
It correctly accepted **208/480** valid cases; the new parser accepts **480/480**.
The old parser accepted 72 cases with known problems: 32 positive cases with
incorrect text and 40 negative/unsupported cases. The new parser has zero such
accepted results on this labelled corpus. These are generated-layout gains,
not an estimated real-bank acceptance percentage.

The final 489 accepted documents contain **16,800 rows**:

- 3,900 private financial rows match independent PyMuPDF coordinate references
  for ordered date, amount, direction and balance. Earlier manual sampling
  covered 108 first-page and eight later-page rows. Agreement between two
  extractors is regression evidence, not exhaustive human ground truth.
- 2,400 rows in the 480 generated positives and 10,500 boundary rows match all
  six labelled transaction fields exactly, including duplicate multiplicity,
  punctuation, reference digits, ordering and explicit `null` balances.
- Private narration/reference fields and generated metadata are **unverified**
  in full-document scoring. Separate metadata tests and sampled evidence do
  not turn absent corpus labels into correct values by assumption.
- Agami and AyonPal rejected/fallback candidates are not counted as extraction
  successes, even when individual candidate rows match. Scanned PDFs verify
  detection/routing only; this run makes no new scanned extraction accuracy claim.

Scoring is independent of production parsing: it canonicalises published label
schemas, uses exact decimals, normalises Unicode representation/whitespace only,
retains punctuation and digits, compares row ordering separately and preserves
identical-transaction multiplicity. Each result includes missing/extra details,
field/metadata matches and mismatches, label defects, page coverage, reasons,
elapsed time and peak worker RSS.

## Remaining failures and limits

| Cases | Current outcome | Why / next evidence needed |
|---|---|---|
| All 200 Agami digital documents | AI fallback | Independent label audit finds balance inconsistencies and/or zero-value rows; some also have parsing limitations. Source labels need repair before they can establish successful extraction accuracy. |
| `Digital_Type1/00001` example | AI fallback | After balance 29,948.69 and debit 1,347.60, the expected balance is 28,601.09; the PDF and JSON print 20,386.59. |
| `Digital_Type2/00001` example | AI fallback | A zero-value row is present; another printed balance transition from 755,268.87 less 252,626.61 prints 549,436.79 instead of 502,642.26. |
| AyonPal Astra, Meridian and Northstar | AI fallback (`needs_ocr`) | Readable text coexists with page-sized raster layers. Manual raster inspection found decorative layers and a usable financial text layer. The automatic preflight cannot yet prove those images are decorative, so these three supported-scope digital layouts are not locally accepted. |
| Five Bankstatemently international files | Actionable rejection | Foreign currencies, credit-card or multilingual portfolio content is outside the single-account INR bank-statement import. |
| Private scans, 200 Agami scans and mixed boundary | AI route | Local OCR is disabled. Provider extraction was not run. |

Unseen encodings, rasterised financial cells in otherwise digital pages,
ambiguous footer/continuation ownership, unlabeled columns, conflicting dates,
unknown account conventions and missing pages without independent evidence can
still cause fallback. Some missing or self-consistent wrong source content is
impossible to prove from balance equations alone. The generated corpus is
English and template-free extraction still needs much broader real-layout
validation before a market-wide 99% claim.

## Run and debug offline

Use the committed lockfile and the local-only benchmark worker:

```bash
uv sync --locked
uv run python scripts/benchmark_statements.py download --public --workers 4
uv run python scripts/generate_statement_cases.py \
  --output /tmp/accounting-statement-corpus/generated --count 600 --boundaries
uv run python scripts/benchmark_statements.py inventory --public \
  --manifest /tmp/accounting-statement-corpus/generated/manifest.json \
  --manifest /tmp/accounting-statement-corpus/generated/boundaries.json \
  --output /tmp/accounting-statement-corpus/evaluation/manifest.json
uv run python scripts/benchmark_statements.py run \
  --manifest /tmp/accounting-statement-corpus/evaluation/manifest.json \
  --split dev --workers 4 --output /tmp/development.jsonl
uv run python scripts/benchmark_statements.py run \
  --manifest /tmp/accounting-statement-corpus/evaluation/manifest.json \
  --split holdout --workers 4 --output /tmp/holdout.jsonl
uv run python scripts/benchmark_statements.py debug \
  --path /path/to/statement.pdf --page 1 --page 2 --output /tmp/statement-debug
uv run python scripts/benchmark_statements.py score \
  --path /tmp/statement-debug/candidate.json --gold /path/to/labelled.json
```

`--id` and `--family` select individual manifest cases. `--timeout` controls the
killable offline worker deadline. `--private-inventory` may add an authorised
inventory plus its independent `full/` financial references; it is deliberately
not required for the public reproduction. Corpus workers always use `--no-ocr`.
Debug PNGs show orange table bounds and blue transaction/source-fragment bounds;
`candidate.json` contains the detailed trace. Never use debug output as customer
UI copy.

The delivered full local artifacts are under
`/tmp/accounting-statement-corpus/evaluation/`: `manifest.json`, `final.jsonl`,
`final.summary.json`, frozen baseline results and resource measurements.
Representative debug runs are under `/tmp/accounting-statement-corpus/debug/`.
Temporary artifacts should be copied to durable private storage if needed;
`/tmp` is not a permanent archive.

## Deployment and optional OCR preparation

The default Render build runs:

```bash
uv sync --locked --no-dev
```

This installs the base dependencies, including `pdfplumber`, without
RapidOCR or ONNX Runtime. When the versioned settings and deployment
environment explicitly enable both `BANK_EXTRACTION_STRATEGY=library_first`
and `BANK_LOCAL_OCR_ENABLED=true`, `scripts/render-build.sh` additionally runs:

```bash
uv sync --locked --no-dev --extra local-ocr
uv run --no-sync python scripts/prepare_local_ocr.py
```

Use `--model-dir` when runtime models are stored in a persistent path:

```bash
uv run --no-sync python scripts/prepare_local_ocr.py \
  --model-dir /var/cache/accounting/rapidocr/models
```

Preparation is an explicit build or install-time action. Runtime OCR checks
for the configured files before constructing the engine and raises a specific
unavailable error when they are missing. It never downloads model weights
during an upload.

The prepared files are:

| File | Purpose |
| --- | --- |
| `PP-OCRv6_det_small.onnx` | text detection |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | orientation classification |
| `PP-OCRv6_rec_small.onnx` | text recognition |

The downloader verifies the configured upstream hashes. Model weights are
separate artifacts from the Python packages; redistribution must retain the
upstream notices and model terms.

## Configuration

These values are versioned in `config.toml` and can be overridden by the
deployment environment:

| Setting | Default | Effect |
| --- | --- | --- |
| `BANK_EXTRACTION_STRATEGY` | `library_first` | `ai_only` bypasses local extraction |
| `BANK_LOCAL_OCR_ENABLED` | `false` | Keeps scans and mixed documents on the existing AI route; enabling it opts into the optional local OCR path |
| `BANK_LOCAL_TIMEOUT_SECONDS` | `180` | Killable local worker deadline; allowed range is 1–600 seconds |
| `ACCOUNTING_LOCAL_OCR_MODEL_DIR` | RapidOCR package `models` | Prepared ONNX model directory when the optional OCR path is enabled |
| `PDF_TEXT_EXTRACTION` | `auto` | Existing AI/PDF extraction behavior after local fallback |

The optional renderer uses 180 DPI, or 2.5 pixels per PDF point. It caps each
rendered side at 10,000 pixels and each image at 50 million pixels, closes PDF
and bitmap handles after each page, serializes OCR engine access within a
worker, and caches the engine for that worker. These rendering bounds apply only when
optional OCR is enabled.

## Locked dependencies, licenses, and resource history

The current lockfile pins the extraction dependencies below. `pdfplumber` is
part of the base environment; RapidOCR and ONNX Runtime are optional.
`pypdfium2` is also explicitly pinned in the optional extra, but remains
installed in the base environment as a transitive dependency of `pdfplumber`. No Docling or PyTorch stack is added.

| Package | Locked version | Role | License / notice |
| --- | ---: | --- | --- |
| `pdfplumber` | 0.11.10 | text-layer words, tables, and geometry | MIT |
| `rapidocr` | 3.9.2 | detector, classifier, recognizer | Apache-2.0 upstream project ([license](https://github.com/RapidAI/RapidOCR)) |
| `onnxruntime` | 1.30.0 | CPU ONNX inference | MIT; package ships its license |
| `pypdfium2` | 5.13.0 | bounded PDF rendering for optional OCR | BSD-3-Clause / Apache-2.0 terms and PDFium notices |
| `numpy` | 2.5.3 | image arrays; transitive | BSD-3-Clause |
| `opencv-python` | 5.0.0.93 | RapidOCR image processing; transitive | Apache-2.0 plus bundled third-party notices |

RapidOCR also brings the pinned transitive packages `Pillow`, `PyYAML`,
`OmegaConf`, `pyclipper`, `Shapely`, `requests`, `colorlog`, `six`, and
`tqdm`. The lockfile, package metadata, and bundled third-party notice files
are the source of truth for redistribution review.

On the current Python 3.13 environment, installed distribution files for
`pdfplumber`, `pdfminer-six` and `pypdfium2` occupy approximately **0.20 MB,
8.55 MB and 8.25 MB**, respectively. This is about 17 MB for those three
packages, excluding shared dependencies and the rest of the application.

The following are historical measurements from an isolated Python 3.13
benchmark environment with the optional RapidOCR stack and bundled small
models. The OCR observations apply only to that optional configuration; the
digital-worker measurement is labeled separately. These are not production guarantees:

- The three ONNX files occupied **31.75 MB**.
- The principal extraction package directories and bundled native libraries
  occupied **402.85 MB**, including the model weights (371.10 MB excluding
  weights). This included `opencv_python.libs`, `numpy.libs`, and rendering
  and geometry libraries. It was installed file size, not compressed image
  size or total application size.
- OCR of one 595×842-point page at 180 DPI took **12.7 seconds** on the first
  call and **11.9 seconds** on a second call in the same process. The first
  call included ONNX session loading.
- A 297-page digital statement completed in **22.11 seconds** with **81.9 MiB
  peak RSS** in a fresh worker without scan OCR. A separate first-call OCR process reached about
  **776 MiB RSS**. Worker timeouts, page caps, and one-page-at-a-time handling
  bound exposure, but an OCR-enabled deployment still needs memory sized for
  that observed peak.


## Final verification and resource measurements

- `uv run ruff check .`: passed.
- Full `uv run pytest`: **497 passed**, with an explicitly disposable PostgreSQL
  database and dotenv loading disabled. The final run took 185.06 seconds while
  corpus workers were active. The disposable database container was removed.
- Frontend `npm run lint`, `npm test` (all nine test files), `npm run build` and
  the bundle budget check passed. Startup JavaScript remains **420.39 kB /
  139.32 kB gzip**. This expansion contains no frontend changes.
- All **489 accepted corpus candidates** additionally pass the production local
  worker's schema, nullable-balance, page-coverage and source-rectangle boundary
  validation. No API requests were needed for this check.
- `git diff --check`: passed. No dependency upgrade, migration, deployment,
  automatic reprocessing or Git push was performed in this expansion.

Resource comparison used three alternating sequential runs of each version
against the same complete private PDFs, frozen parser modules and installed
runtime. All 18 runs were accepted with stable row counts and empty reasons.
Peak RSS is measured by `/usr/bin/time` in the worker, not the parent benchmark.

| Document | Pages / rows | Baseline median | Current median | Time change | Baseline peak RSS | Current peak RSS | RSS change |
|---|---:|---:|---:|---:|---:|---:|---:|
| Short ICICI (`doc02`) | 2 / 12 | 0.404 s | 0.451 s | +11.60% | 73.91 MiB | 76.11 MiB | +2.98% |
| Equitas (`doc05`) | 297 / 2,226 | 22.879 s | 25.826 s | +12.88% | 116.14 MiB | 131.77 MiB | +13.45% |
| HDFC (`doc07`) | 15 / 128 | 2.865 s | 3.058 s | +6.74% | 77.11 MiB | 79.72 MiB | +3.39% |

No representative median exceeded the 20% time or memory regression threshold.
During development, unconditional glyph deduplication caused excessive work;
its spatial precheck now avoids that work when there are no overprinted glyphs.
Finalising completed transactions also reduced retained fragment data. The
10,000-record worker's observed peak fell from 240.73 to 226.66 MiB after that
change, while retaining all labelled fields.

The final boundary observations were **7.95 s / 100.80 MiB** for 500 pages and
500 records, and **44.76 s / 226.66 MiB** for 500 pages and 10,000 records. These
are generated workloads and shared-host timings, not production guarantees or
an assurance that every 500-page statement fits the same cost. The existing
180-second worker deadline, 500-page and 10,000-record limits remain in force.

The median comparison is stored in
`/tmp/accounting-statement-corpus/evaluation/performance-private-frozen-v-current.json`.
It supersedes the earlier historical resource figures above for this release.

Versioned deliverables: [per-document results](STATEMENT_CORPUS_RESULTS.csv),
[aggregate results and implementation hashes](STATEMENT_CORPUS_SUMMARY.json),
[corpus manifest](../scripts/fixtures/statement_corpus_manifest.json),
[benchmark entry point](../scripts/benchmark_statements.py) and
[source-first PDF generator](../scripts/generate_statement_cases.py).


## Follow-up: extended HDFC statement and signed reversals

The later user-supplied `newhdfc.pdf` exposed two cases absent from the initial
corpus: a negative debit entry and a compact `STATEMENTSUMMARY` heading.
The previous short HDFC file lacks that reversal, so it passed the same generic
parser while the extended file correctly failed its financial checks.

Fixed separate-column signs relative to their printed column: a negative debit
becomes a positive Deposit/Receipt, and a negative credit becomes a positive
Withdrawal/Payment. Amount-plus-direction and signed-amount conventions remain
separate. Conflicting Dr/Cr markers still reject. This uses the printed sign,
not a guessed amount or a balance-driven autocorrection.

Banks may retain reversals in signed debit/credit column totals and count those
rows under the original column. The parser now translates only supplied totals
and counts into canonical money-direction totals. It preserves the original
summary in `summary_evidence.printed_summary` and the original column, signed
amount and text in each reversal's `source_reversal` evidence. That evidence
is validated at the worker boundary and retained in stored raw statement JSON.
Incorrect printed totals remain incorrect after translation and still reject.
The compact summary heading is recognised without changing narration text.

The actual full import function accepted **88 pages / 767 transactions** with
**zero AI calls, zero OCR pages, and `PASSED OK` validation**. Independent
PyMuPDF coordinate reading matched all 767 dates, amounts, directions, balances
and source-page numbers. All balance transitions match exactly. Source signed
debits, credits and column counts also match the printed summary. Full narration
accuracy was not independently labelled for this new document.

The original **1,021-case corpus** was rerun after the fix: the same 489 local
acceptances, 487 fallbacks and 45 rejections, with zero known incorrect accepted
results in labelled fields. The original HDFC file still has 128 matching rows.
The new private file is additional to that frozen corpus; its 767 rows are not
retroactively counted in the original 3,900-row baseline.

Reproduction/evidence: `tests/test_statement_reversals.py`,
`/tmp/accounting-newhdfc-fixed/verification.json`, and
`/tmp/accounting-statement-corpus/evaluation/hdfc-fix-regression.jsonl`. The
earlier manifest/results and implementation hashes describe the initial
corpus snapshot; this follow-up records the later code change separately.

Follow-up checks: **505 backend tests passed** against disposable PostgreSQL;
the strengthened compact-summary PDF fixture also passed its focused rerun.
Ruff, frontend lint, all nine frontend test files and the production build pass.
The local worker completed this PDF in approximately **18.1 seconds / 93.94 MiB
peak RSS**, compared with the failing pre-fix run's 18.1 seconds / 93.89 MiB.
These are local observations, not a production latency guarantee.
