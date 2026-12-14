# Isolated PDF Agent Lab

This is an experimental CLI, not an application extraction route. It compares
local extraction (A), the existing recipe pipeline (B), an agent investigating
each document (C), and an agent learning a frozen reusable parser (D). C and D
always have a separate final summary request. Nothing here promotes a parser to
the production registry or changes upload/posting behaviour.

## Run locally

Run from the repository root. The lab has its own `uv.lock`; its dependencies
match the existing application versions. The container uses the hash-locked
`requirements.lock`. No new agent framework or PDF dependency was introduced.

```bash
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner build
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner inventory
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner select var/pdf-agent-lab/inventory.json
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner run var/pdf-agent-lab/selection.json --arms A --output var/pdf-agent-lab/local-baseline
```

The image must be rebuilt after source changes. Runs verify its source digest,
record its immutable image ID, snapshot the actual working-tree source (including
uncommitted extraction work), and record dependency versions and prompts. The
build context is allowlisted: no `.env`, database, customer PDFs or gold labels.

To run the paid comparison, provide **only** `PDF_AGENT_LAB_API_KEY` through your
local process environment. The lab will not read the application's key or `.env`.
Use a separate provider key with a spending cap. Do not put keys in manifests,
command arguments, the repository or chat.

```bash
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner run var/pdf-agent-lab/selection.json --arms A B C D --repeats --budget-inr 500 --output var/pdf-agent-lab/comparison-01
```

The default model is `google/gemma-4-31b-it`, pinned to `coreweave/fp4` with
fallbacks disabled and temperature zero. A public capability check and a paid
image/JSON smoke test precede the benchmark. An unavailable endpoint fails closed;
there is no silent provider or model substitution.

The same private SQLite ledger, `var/pdf-agent-lab/first-experiment-budget.sqlite`,
is shared across run directories and restarts. It limits estimated spend to ₹500:
₹50 smoke, ₹350 comparison, ₹100 repeatability. Unused smoke allocation can fund
comparisons, and remaining comparison allocation can fund repeats. Every request reserves the full
model context plus maximum output before dispatch. This deliberately conservative
reservation includes image tokens and reasoning output. Provider-reported cost
reconciles the reservation. Failed/uncertain requests or unknown usage stop further
paid calls; there are no automatic retries. Do not delete or replace the ledger
to work around a stopped experiment. An explicit user exception for one request may use
`Budget.hold_unknown(request_id, authorization=...)`: its actual cost stays unknown,
its full reservation counts against every applicable cap, and the approval is
persisted. Any subsequent unknown request still stops execution. This is never
applied automatically unless the user explicitly approves the same rule for further
interruptions; record that approval with `--hold-unknown-authorization TEXT`. The
controller holds only ended attempts; overruns and unknown pricing still stop the run.

To continue an interrupted comparison in a fresh output directory, pass
`--resume-from PREVIOUS_RUN`. Completed paid attempts and baseline results are
retained, completed learning artifacts are restored, and unfinished cases run
again. The previous run remains intact. The manifest and extraction source must
match; only budget/controller changes are permitted. Retained failures are not
retried to improve the reported score.

`--usd-inr` freezes the accounting conversion (default 100 INR/USD, plus a 10%
contingency). Reported INR includes that contingency, not a claim about your final
tax-inclusive invoice. Verify the conversion before the first live run; an existing
ledger refuses a changed rate or limit. A provider key cap is the independent
billing safeguard.

## Tools and parser contract

The agent can inventory every page, read words or characters with either reader,
search anchors, inspect ruled/text/explicit table candidates, render coordinate
overlays, inspect page transitions and run Python. Current preflight rejection
does not block raw evidence tools. All coordinates are unrotated, crop-relative
PDF points, with recorded crop/rotation matrices. Canonical IDs are `p1w0` (word)
or `p1c0` (character); the PDF hash and dependency versions identify their source.

Generated code defines `extract(pdf)`, where `pdf` exposes `PDFTools`. It returns:

```json
{
  "transactions": [{
    "date": "02/04/2026", "description": "Supplier invoice",
    "amount": "10.00", "direction": "Withdrawal", "balance": "990.00",
    "reference_number": null,
    "evidence": {
      "date": {"ids": ["p1w10"], "derived": false},
      "description": {"ids": ["p1w11", "p1w12"], "derived": false},
      "amount": {"ids": ["p1w13"], "derived": false},
      "balance": {"ids": ["p1w14"], "derived": false},
      "direction": {"ids": ["p1w8", "p1w13"], "derived": true, "rule": "debit_column"}
    }
  }],
  "processed_pages": [1], "excluded": []
}
```

IDs in this example are illustrative. Amounts must match source values; missing
money cannot be inferred. Direction cites its header/marker and amount. Financial
lines excluded from transactions require source IDs and an explicit reason.
Validation independently resolves IDs, adds raw values and normalized rectangles,
checks duplicate amount ownership and possible uncovered transactions, and reuses
the existing exact Decimal financial validator. It never changes source values.
Coverage and format matching are conservative heuristics, not proofs of accuracy.

Python runs as a non-root user inside a read-only, networkless Docker container
with no credentials, 2 CPUs, 2 GB RAM, 64 processes, a 64 MB scratch filesystem and
a 60-second execution limit. The PDF is a read-only copy. There is **no host Python
fallback**. The controller alone can call the fixed model endpoint. Gold data is
never mounted into the worker or placed in the agent conversation.

The agent can make at most 16 model requests / 32 tool executions per episode.
Only bounded text and selected image crops enter model context. A final summary
stage scans labels across all pages, flags truncated evidence, binds returned
fields to source IDs, and reports its cost independently.

## Learning, freeze and evaluation

Inventory deduplicates by SHA-256, retains all copy paths and records existing
audit outcomes separately. Metadata manifests supply known statement groups.
Unclassified related variants conservatively stay in one group. Review grouping
before claiming unseen-format performance. `select` chooses up to 30 digital PDFs,
including the three known AyonPal problem cases when available and short/median/
long representatives from reusable families. Single-document families are
`document_only`; they do not establish format reuse.

For D, learning code is tried on development documents. A successful development
validation freezes code, source hashes and page profiles into an immutable parser
artifact. Profiles describe dimensions, fonts, header vocabulary and column
positions; **page count is not part of matching**. Every page must match a known
profile. New or ambiguous layouts are unsupported, never silently accepted.
Held-out statements do not repair the parser or change its profiles. B shares its
lab recipe store during learning/development; each evaluation statement receives
an isolated copy, so one held-out document cannot teach another.

Separate stages are also available:

```bash
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner run var/pdf-agent-lab/selection.json --arms D --mode learn --output var/pdf-agent-lab/learning-01
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner run var/pdf-agent-lab/selection.json --arms D --mode reuse --registry var/pdf-agent-lab/learning-01/parsers --output var/pdf-agent-lab/reuse-01
```

For a wider replay, create a manifest with the desired inventory records and a
`split` for each document, preserving statement-group boundaries. Reuse runs
still charge the mandatory summary call; there is no claim that all 1,317 PDFs
can receive paid processing within ₹500. Budget-skipped documents are explicit.

Independent reference data must come from the PDF, not a candidate extractor.
The lab never promotes existing publisher JSON to verified truth automatically.

```bash
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner gold-template var/pdf-agent-lab/selection.json --id DOCUMENT_ID --output var/pdf-agent-lab/reference.json
# Independently transcribe and audit the source PDF into reference.json.
uv run --project experiments/pdf_agent_lab --frozen -m experiments.pdf_agent_lab.runner bind-gold var/pdf-agent-lab/selection.json --id DOCUMENT_ID --reference var/pdf-agent-lab/reference.json --output var/pdf-agent-lab/audited-selection.json
```

The reference records reviewer, verification date, page/geometry checks and
ambiguous fields. PDF and reference checksums must match. An exact pass requires
complete audited row fields, metadata and geometry. Printed arithmetic defects
are reported separately from transcription errors. Missing references produce
`unscored`, never a pass. Partial references remain `partially_scored`.

Only `end_to_end.status == "passed"` counts as a full workflow pass. It requires
successful extraction without review, source/page validation, complete financial
validation, all four financial summary fields, one completed separate summary
request, known model usage, diagnostics and an exact match to fully audited
references. `accepted` remains an internal parser result. Missing reference or
summary-call evidence is unverified; it cannot become a pass. Audited absence of
an optional field permits null or omission, but an invented value still fails.

Outputs include `report.html`, `results.csv`, `results.json`, `summary.json`,
overlays, model requests/usage and tool traces. The report separates acceptance,
exactness, incorrect acceptances, summary cost, latency and peak worker memory.
It computes measured amortization only when comparable, fully scored held-out
results exist. It never declares production readiness.

## Verification

```bash
uv run pytest tests/test_pdf_agent_lab.py
PDF_AGENT_LAB_DOCKER_TESTS=1 uv run pytest tests/test_pdf_agent_lab.py
```

The fixtures exercise page counts 1/2/10/100/500, rotation/crop transforms, source
binding, missing/duplicate rows, immutable parsers, split leakage, budget restarts,
provider pinning, and real container network/write/timeout controls. They test lab
mechanics; they do not establish accuracy on unseen bank statements.

## Configuration compatibility gate

Before interpreting a model failure, `fit_trial` requires a known configuration
that executes successfully on every selected PDF. It tests literal pdfplumber
strategies/tolerances and row-boundary settings using the existing assembler,
without silently falling back to another reader. Its schema does not claim to
support arbitrary heading aliases, explicit coordinates or generated parsers.
Raw table probes, words and crops remain available even if the old hint/preflight
route cannot build a packet. Representative pages are only model context; local
extraction still processes the whole document.

```sh
PYTHON_DOTENV_DISABLED=1 uv run python -m experiments.pdf_agent_lab.fit_trial prepare --oracle var/pdf-agent-lab/config-contract-audit-2026-10-03 --output var/pdf-agent-lab/config-fit-new
PYTHON_DOTENV_DISABLED=1 uv run python -m experiments.pdf_agent_lab.fit_trial run --output var/pdf-agent-lab/config-fit-new
```

The image must match the current source snapshot. Preparation is offline. Add
`--model qwen36` to `prepare` to select Qwen3.6-35B-A3B on Darkbloom/fp4, or
`--model qwen38_flash` for Qwen3.8 Flash on Alibaba, or `--model gemma` for
Gemma 4 31B on CoreWeave/fp4; the default is Claude Sonnet
4.6 on Anthropic. `run` reads the pinned model/provider from the
saved design and rejects a mismatch. Both use only `PDF_AGENT_LAB_API_KEY`, the
original shared ₹500 ledger, at most two configuration calls and one separate
summary call per PDF. Strict JSON Schema is transmitted to the provider; full
Pydantic validation still runs locally, including constraints Claude's grammar
cannot enforce. Qwen responses may have one whole-response JSON Markdown fence
removed before the same strict validator runs; this is logged separately. Prose,
duplicate keys and invalid values still fail. No value-changing repair is applied.

The 2026-10-03 compatibility run passed all seven transaction sets (3,900 rows,
116/116 independently labelled financial rows), but zero documents passed every
separate-summary check. All selected model settings were already-working library
defaults. This demonstrates a working interface, not model superiority, complete
independent accuracy, or reusable parsing of unseen layouts. Full traces and the
report are private under `var/pdf-agent-lab/claude-fitting-2026-10-03/`.


Additional Qwen trials (2026-10-03) are recorded under
`var/pdf-agent-lab/qwen-fitted-comparison-2026-10-03/`. Qwen 3.6 passed five
transaction sets, failed HDFC after two usable configurations, and could not
obtain a configuration for Bank of Maharashtra after three rate-limited attempts.
Qwen 3.8 Flash passed Bank of Maharashtra and HDFC transactions, returned an
out-of-contract configuration for ICICI, and had four other PDFs blocked by
upstream rate limits. Neither Qwen run passed every summary/validation check.
These incomplete trials do not establish a model accuracy ranking.

The approved unused-allocation carryover now also lets comparison runs borrow
unused repeatability funds. The original ₹500 ceiling, exchange rate, contingency,
and held maximum charges are unchanged. A test verifies that carryover cannot
allow total reservations above ₹500. Schema-invalid configurations receive the
same one repair opportunity as configurations rejected by local extraction.

### Reliability hardening replay (2026-10-04)

The application checkpoint is `ca86bbe`. The current hardening run is private at
`var/pdf-agent-lab/hardening-2026-10-04/`. Its inventory is rebuilt from `Docs`,
`benchmarks`, and `var`, excluding the lab output itself and symlinks. Every
source is hashed again. The snapshot includes duplicate paths, page features,
format families, statement groups, provenance, and label quality; an old corpus
count is never used as the denominator.

Build separate baseline/current images with `sandbox.build_image` from the
checkpoint and current allowlisted source respectively. Their immutable image
IDs and source hashes are recorded in `baseline-image/image.json` and
`hardened-image/image.json`. Then run:

```
PYTHON_DOTENV_DISABLED=1 uv run python -m experiments.pdf_agent_lab.hardening \
  --output var/pdf-agent-lab/hardening-2026-10-04 --workers 4
```

This is a zero-model replay of the frozen Gemma configuration, **not** a claim
that local acceptance equals exact extraction. Saved per-PDF results make the
replay resumable. Scans, worker timeouts and missing/changed sources are separate
outcomes. No production registry is queried or modified.

For a paid paired comparison, freeze up to 30 cases in `paid-manifest.json`.
Run the absolute `hardening_paid.py` path with `PYTHONPATH` pointing to each
frozen application source directory and `--arm baseline` / `--arm hardened`.
The only accepted credential is `PDF_AGENT_LAB_API_KEY`, supplied explicitly in
the process environment. Run each arm serially because the controller patches
its own model client. Its local extraction runs in the corresponding pinned,
networkless image; source labels never enter that image or model input.

The independent `hardening-budget.sqlite` has a ₹500 ceiling, ₹100/USD planning
conversion and 10% contingency. Requests reserve full endpoint context and
output limits before dispatch; current endpoint prices are captured in traces.
Interrupted requests retain their full maximum under the explicit hardening
plan authorization. `--repeat` runs six development cases three times with
fresh call caches against the same ledger. Registry candidates remain lab-only
and are not promoted by review or benchmark acceptance.

The final report is generated without provider access:

```
PYTHON_DOTENV_DISABLED=1 uv run python -m experiments.pdf_agent_lab.hardening_report \
  --output var/pdf-agent-lab/hardening-2026-10-04
```

`hardening_paid.py --offline-responses` replays recorded responses from the
comparison registry into a new `frozen-responses` output. A cache miss is an
explicit failure, never a paid fallback. It records the controller source
snapshot, dependency versions and worker image; `--manifest` selects a separate
named series such as an explicitly identified synthetic cost example. Always
retain the same budget ledger when resuming an authorized experiment.

To rebuild inventory independently, use the existing `runner inventory` command
with `--root Docs --root benchmarks --root var` and a new output path. The corpus
module excludes the `pdf-agent-lab` output directories and symlinks. Apply the
recorded provenance/source-label audit before comparing categories. New files
may change counts; do not overwrite the frozen manifest used for a completed run.

The reviewed-launch report, including unmet accuracy gates and all skipped-test
explanations, is `Docs/BANK_STATEMENT_RELIABILITY_HARDENING.md`. Private HTML,
CSV/JSON and source overlays stay under the run directory, outside Git.
