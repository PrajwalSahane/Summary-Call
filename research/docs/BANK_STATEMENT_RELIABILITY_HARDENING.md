# Bank statement reliability hardening — 4 October 2026

**Outcome: implemented for controlled source review. Broad automatic launch is not established.**

The application now keeps safe partial transactions as a blocked draft, preserves its PDF, and requires durable, evidence-bound review decisions before verification/posting. Matching balances cannot clear a coverage gap. The experiment found a recovery improvement and one additional local acceptance; it did not establish general extraction accuracy.

## Application changes

The existing configuration/local-parser/separate-summary architecture remains. No new runtime dependency or model framework was introduced. Full-document AI and automatic OCR remain disabled.

- Review version 1 separates source completeness, financial reconciliation and posting permission. Stable issues carry source regions, affected fields, source transaction IDs and permitted decisions. Repeated problems on separate pages remain separate issues.
- Individually valid native rows survive incomplete extraction. Required dates, positive exact amounts, directions and bounded source evidence are checked; unsafe rows become review regions, never fabricated zero-value transactions. An uncertain layout packet can still yield a native blocked draft.
- The existing processing-job persistence/idempotency path saves drafts and retains their private source. Original extraction JSON and source evidence remain distinct from edited values.
- Company-authorized reviewers can correct entries, link supplied entries, identify non-transaction regions, or confirm source blanks/absent totals. Decisions require source confirmation, a reason and the expected review revision. They are audited with reviewer identity and source hash. Stale decisions, foreign transaction IDs, posted-row edits and pending-posting changes are rejected.
- Relevant edits invalidate acknowledgments. Revalidation updates current row flags and review counts; posting also verifies the stored source hash. Legacy unposted statements with missing evidence require explicit source review. Existing posted recovery remains idempotent.
- A targeted source preview uses the second installed engine and preserves rotation/crop coordinates, including serialized Decimal rectangles. Counts come from all server-side issues, independent of transaction pagination.
- Summary-only retries issue one explicit request without re-extracting transactions or learning configurations. Unknown summary cells retain other valid fields. Request failures remain distinct from absence. Printed, calculated and reviewer-entered values are separate. Clearing a previous total requires an explanation and renewed source review.
- Absent totals can receive audited approval only when other applicable checks permit it. The label is **Reviewed — totals unavailable**, not Passed. Manual review does not promote a reusable parser. Existing multi-document recipe verification remains required.
- Shared parsing retains existing coverage, date/order, direction, reversal, money, wrapping and layout safeguards. Mixed PDFs preserve readable native rows and expose unreadable regions; no OCR is automatically invoked. Unsupported currency/account/card cases remain blocked.

Schema migration 004 adds `transactions.source_evidence`, `statements.review_revision` and `statements.original_extraction_json`. It runs through the existing initializer. Existing money, validation, audit and posting contracts are retained. New review endpoints are under `/api/bank-review/{statement_id}`: `issues`, `issues/resolve`, `issues/{issue_id}/region/{index}` and `summary-retry`. Statement revalidation accepts an expected review revision and a summary-change reason. Draft exports identify their review status.

## Measured results

The rebuilt inventory contains **1,449 files / 1,319 unique PDFs**: 1,110 digital, 4 mixed and 205 scanned. The 130 extra paths are byte-identical copies. These are measured current counts, not the old inventory denominator.

| Frozen local replay | Baseline | Hardened |
|---|---:|---:|
| Validation-only accepted | 447 | 447 |
| Needs review | 606 | 606 |
| Explicit unsupported | 60 | 60 |
| Worker timeout | 1 | 1 |
| Scans excluded from digital replay | 205 | 205 |

All 1,114 digital/mixed documents were attempted in both networkless frozen images. The timeout is a dense synthetic 500-page document hitting the unchanged 60-second worker limit. **447 is not an exact extraction pass count.** Most corpus documents have no independent complete reference.

Within the same local outputs, **67 additional documents can now retain 1,353 safe rows as blocked drafts**. Another 206 were already eligible for the previous financial-review path. This is a recovery gain, not evidence that the new rows are all independently correct.

| Paired paid comparison, same 30 PDFs | Baseline | Hardened |
|---|---:|---:|
| Local validation accepted | 9 | 10 |
| Documents with safe rows available for review | 15 | 17 |
| Explicit unsupported classification | 0 | 5 |
| Median episode latency | 14.23 s | 14.14 s |
| Maximum observed parser memory | 125.44 MiB | 162.92 MiB |
| New-contract automatic posting eligibility | Not measured | 0 |

The extra acceptance is a 297-page statement whose layout inspection exceeded its bounded packet rules. Local extraction now preserves its 2,226 rows while summary/format review remains blocked. Its first and final page financial labels (11 rows) were checked again against the rendered source. The five newly explicit unsupported results are foreign-currency cases previously reported as layout-evidence failures.

None of the 30 hardened cases received automatic posting approval. Summary semantic errors, absent/ambiguous fields, arithmetic contradictions or format review still require action. These cases do not measure the amount of human review time needed.

## Accuracy evidence and limitations

- Two independently labelled public synthetic examples were rechecked against every source page: **0/2 exact document passes in either arm**, with 30 missing labelled rows. Printed opening/closing values were also not recovered in these cases. A third 24-row example has clipped/overlapping source fields and is excluded from exact-document scoring.
- Historical manually labelled financial subsets across six private corpus files improved from **93/104 to 104/104 matching rows**, in the labelled order. These compare date, amount, direction and balance on selected pages. Descriptions, references and the remaining pages are not independently scored. This is not six exact-document passes.
- No incorrect automatic acceptance was observed in the two source-scored examples or the automated adversarial cases. The source examples were previously exposed, and both failed extraction. **There is no fresh, independently verified real-bank held-out cohort here**, so the required held-out accuracy gate is not established.
- Six difficult development cases ran three fresh model episodes each: all six had identical transaction outputs and field-outcome states across repeats; all 18 still needed review. Stability is not correctness.
- Frozen-response replay reproduced native transaction fields and local acceptance for all 30 cases without provider access. Review-generated source IDs are excluded from that comparison. Exact worker images, PDF hashes and live request/response traces are retained. The final controller is frozen for reproduction; individual early live controller edits did not each have their own snapshot, so this is a disclosed provenance limitation.
- Synthetic 1-, 2-, 10-, 100- and 500-page mechanics tests retain all rows and stable source IDs. The separate dense 500-page corpus timeout still applies; lightweight mechanics success does not prove every 500-page statement meets the time limit.

## Spend and reuse

The new independent ledger recorded **146 completed requests**, **₹46.7837524** total charged against the ₹500 ceiling, and **₹0 unknown reservations**. This includes capability checks, both comparison arms, adapter-error reruns, 18 repeat episodes and two additional synthetic cost probes. Planning conversion is ₹100/USD plus 10% contingency; this is not a quoted exchange rate or a full hosting cost. Endpoint pricing and usage are stored with the private traces. No production model key or shared recipe registry was used.

A known-compatible synthetic 10-page fixture with **30 transactions** reused a lab-only candidate configuration:

- One summary call; **zero learning calls**.
- 411 input / 127 output tokens; provider cost **$0.00008428**, or **₹0.0092708** with the lab assumptions.
- 8.07 seconds end to end; 86.43 MiB observed parser peak memory.
- All local transaction checks passed. Posting remained blocked because the experimental configuration was not promoted.

An earlier ten-page synthetic probe with a different unsupported local layout failed with zero retained rows, used a summary plus one repair call and cost ₹0.2294644. That failed probe remains in the report and ledger. Neither example estimates average customer transaction density or typical real-statement cost.

All 30 paired cases had cache misses and no configuration was promoted; summary/format uncertainty prevented that. Therefore **learning-cost break-even and real-customer recurring cost are unmeasured**, not zero. Separate persistence/reuse tests verify that a compatible configuration processes a different page count with only the summary call and survives restart/company isolation.

## Release gates

| Gate | Evidence / status |
|---|---|
| Known extraction gaps block posting | Passed boundary and end-to-end regression tests, including offsetting omissions that still balance |
| Review persistence, ownership and concurrency | Passed disposable PostgreSQL tests, cancellation/stale/concurrent decisions and source-hash replacement checks |
| Compatible reuse avoids learning calls | Passed restart/new-document tests and the synthetic 10-page paid compatibility probe |
| Source retained, retries do not duplicate drafts | Passed upload → draft → correction → review → revalidation → verification test |
| Existing posted recovery remains safe | Existing mocked-Tally posting/idempotency suite passes |
| Full AI/OCR disabled; budget respected | Passed routing tests, isolated benchmark and settled ledger |
| No regression on checked references | No observed regression in the reported source checks; coverage is limited |
| No incorrect automatic acceptance on scored held-out cases | **Not established: no fresh real-bank held-out set** |
| Broad extraction readiness | **Not established: labelled failures and substantial review demand remain** |

The implementation is suitable for a controlled reviewer-led trial, where unresolved issues remain blocked. Do not expand automatic approval based on these acceptance numbers alone.

## Verification

- `uv run ruff check .`: passed.
- Full disposable-PostgreSQL `uv run pytest -q -rs` with `PDF_AGENT_LAB_DOCKER_TESTS=1`: **1,067 passed, zero skipped**, in 365.43 seconds. This includes the real networkless-container isolation check and the new partial-summary/rotated-region cases.
- Frontend `npm run lint`: passed; `npm test`: **48 passed**; `npm run build`: passed. Startup JavaScript remains within the existing budget: 423.18 kB / 140.28 kB gzip.
- Browser review-queue checks exercised cancellation, saving/reload and a failed summary retry with mocked API responses. Real persistence/authorization/concurrency were tested separately against disposable PostgreSQL. Source overlays were visually inspected. The report HTML could not receive an in-browser file preview because the browser's local-file policy blocked it; its generated tables/links and overlay assets were checked locally.
- No live Tally company or production database was used. No runtime dependency or lockfile changed.

## Remaining failures, in priority order

1. **Summary evidence grouping/semantic failures.** Invalid metadata/disclosure bindings still discard a request; manual review is available, but this needs generic field-level recovery and independently checked examples before reducing review demand. Unknown-cell partial recovery is implemented; arbitrary malformed bindings are deliberately still rejected.
2. **Unrecognized layouts and ambiguous source text.** Two fully checked public examples still fail. Investigate their native regions with the existing second-engine tooling, keeping field/source checks intact and avoiding bank-specific patches.
3. **Independent accuracy coverage.** Add consented, previously unseen real statements with complete row/summary labels, grouped by related source variants. Existing synthetic and selected-page labels cannot establish general accuracy.
4. **Dense long-document latency.** Profile the observed 500-page timeout before any capacity change. Current limits remain enforced; no silent skipping or OCR/full-AI fallback.
5. **Real configuration amortization and review effort.** Measure reviewed multi-statement format promotion, reuse frequency and human time on the next controlled cohort. The present comparison supplies no defensible learning-cost break-even.

## Artifacts and reproduction

Initial recoverable application checkpoint: `ca86bbeab58c593d197cf26493876590737e846a`. Backend/tests: `cc0075c`. Review UI: `7b0be43`.

Private artifacts live under `var/pdf-agent-lab/hardening-2026-10-04/` and are excluded from Git: inventory and label audit, pinned images/source hashes, controller snapshots, model/tool traces, independent budget ledger, per-PDF results, comparison/corpus/repeatability CSVs, source overlays and `report.html`. Credentials and original PDFs are not committed.

Rebuild the private report without model calls:

```sh
PYTHON_DOTENV_DISABLED=1 uv run python -m experiments.pdf_agent_lab.hardening_report \
  --output var/pdf-agent-lab/hardening-2026-10-04
```

See `experiments/pdf_agent_lab/README.md` for corpus inventory, frozen local replay, paired paid runs and offline response replay. Preserve the existing ledger when resuming this experiment; a new directory must not silently reset its spending authorization.
