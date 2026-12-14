# Agami-only extraction diagnosis — 21 September 2026

## Scope and result

Checked all **200 locally available Agami digital PDFs**: 100 Type 1 and 100 Type 2.
Each file was passed through the current primary native parser and every-page
guidance evidence preparation. No non-Agami fixtures were included. No new paid
requests were made and no application code was changed.

The audit also inspected saved real `compact-structure-v9` responses for Type 1
00001, Type 1 00015 and Type 2 00001, replayed the uploaded 00015 response locally,
and visually inspected representative source pages. This is **not** a 200-document
live-guidance success-rate measurement. Publisher JSON is not independently
verified gold; it contains arithmetic defects and differs from printed text.

| Observed condition | Type 1, 100 PDFs | Type 2, 100 PDFs |
|---|---:|---:|
| Native financial acceptance | 0 | 0 |
| Native running-balance mismatch | 100 | 100 |
| Native printed-summary mismatch | 91 | 93 |
| Spurious `LTD` document candidates | 28 | 30 |
| Failed-activity labels / ambiguous financial rows | 80 | 70 |
| Header candidates containing nonheading words | 0 | 18 |
| Native unresolved table content | 0 | 100 |

Conditions overlap; counts must not be added. Every publisher-labelled document
also has arithmetic defects. This is corroborating evidence, not a manual visual
audit of every page. The zero native acceptance rate does not mean zero extracted
transactions or establish the outcome of a fresh model call on every PDF.

## Confirmed causes

1. **Account-holder text is misidentified as currency-like metadata.**
   `currency_word()` in `accounting/statement_hints.py` accepts any three uppercase
   letters. `LTD` therefore becomes a candidate value, leaving the company name as
   its apparent label. The model contract has no account-holder role or valid
   classification for this malformed candidate. On the latest Type 1 00015 upload,
   candidates d2/d3 were `unknown`, triggering `model_uncertain` and fallback.
   This upload used v9; it is not a stale-process or feature-flag failure.

2. **Type 2 has two distinct reference columns.**
   Transaction ID and Cheque No. both reasonably classify as `reference`.
   `bind_classification()` in `accounting/statement_guidance.py` forbids duplicate
   meaningful roles, producing `duplicate_column_role` on Type 2 00001. Renaming
   the cheque column to auxiliary would misrepresent its meaning. The internal
   source model must preserve both reference types and map them deliberately to
   the existing public transaction contract.

3. **Wrapped body text contaminates heading evidence.**
   `regions()` in `accounting/statement_hints.py` walks backwards from a line
   containing financial values and includes preceding nonnumeric lines. A wrapped
   description may start above the numeric baseline within the first transaction
   row. On Type 2 00001 page 6, “Dividend Cr-INVESTMENT SERVICES” was included in
   the heading, preventing the grid match and collapsing nine columns into four
   provisional cells. The saved response marked this apparent second layout
   unknown. The rendered page clearly separates the table header and transaction.

4. **Failed activity is treated as an unreadable financial transaction.**
   Type 1 contains failed activity with blank debit/credit cells; Type 2 publisher
   labels often encode these as zero amounts. The native amount rules require a
   nonzero amount. Type 2 00001 page 3 row 64 prints a failed insufficient-funds
   withdrawal with a **blank** amount cell and unchanged balance. Its JSON says
   zero. Native extraction reports 160 rows against 161 publisher rows, omitting
   that activity and rejecting the document. This needs a source-preserving
   activity/review policy, not a fabricated amount or silently skipped row.

5. **Financial validation failure is distinct from extraction failure.**
   Actual printed balances contradict the printed transactions in representative
   pages. For example, Type 1 00015 page 1 prints a prior balance of 648,866.40,
   a debit of 973.93 and a resulting balance of 1,257,946.78; arithmetic yields
   647,892.47. Type 2 00001 page 6 row 159 similarly prints 109,527.96 after
   875,926.61 minus 582.41, which yields 875,344.20. Another model call cannot make
   these source values reconcile without changing them. Complete extraction
   should remain available for review with posting blocked; financial failure
   alone must not be reported as successful acceptance or repaired silently.

## Saved guidance outcomes and isolation

| PDF | Actual saved v9 outcome |
|---|---|
| Type 1 00001 | One guidance request; 162 rows; review required for printed arithmetic |
| Type 1 00015 | One request; `model_uncertain`; fallback from malformed `LTD` candidates |
| Type 2 00001 | One request; `duplicate_column_role`; additional unknown contaminated layout |

For Type 1 00015, replaying the saved response reproduces the failure. In a
temporary isolated diagnostic, removing only the two malformed nonfinancial
`LTD` candidates allows source-bound assembly of all **165 rows**. Dates, amounts,
directions, balances and references match all 165 publisher labels. Four
descriptions differ at printed midword line wraps. Only printed-summary and
running-balance rejection reasons remain. This isolates the blocker; it is **not
a deployed fix or a new live model success**.

The earlier 95.4% score came from the valid subset of a largely locally generated
regression corpus. It did not establish Agami coverage. Agami results must be
reported separately as extraction completeness, source fidelity, fallback rate,
and financial review status.

## Fix priorities established by the audit

Correct currency/metadata candidate discovery; support distinct reference column
meanings; use physical header boundaries before body-line heuristics; preserve
failed activity explicitly; then verify that complete extraction with source
arithmetic contradictions reaches review without extra extraction calls. Preserve
amounts, source evidence and posting safeguards throughout. Re-test the Agami
corpus before making another support or accuracy claim.

Aggregate evidence: [AGAMI_ONLY_DIAGNOSIS_RESULTS.json](AGAMI_ONLY_DIAGNOSIS_RESULTS.json).
Private per-document results and the isolated replay are under
`var/layout-guidance/agami-audit-2026-09-21/`. The run completed with no audit
exceptions and zero provider calls.
