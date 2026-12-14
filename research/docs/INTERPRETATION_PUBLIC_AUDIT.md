# Public interpretation corpus audit

Audited 19 September 2026 against `Docs/public-bank-statements/manifest.json`,
`Docs/PUBLIC_STATEMENT_LABEL_AUDIT.md`, the independent AyonPal labels, the
independent Dhrumil labels, and public source documentation. The manifest is
[`scripts/fixtures/interpretation_public_manifest.json`](../scripts/fixtures/interpretation_public_manifest.json).

The requested target was 20 digital PDFs across at least 10 layout families.
The audit records 10 existing digital PDFs across 10 families:

| Families | PDFs | INR English single-account digital PDFs | Independent row gold |
|---:|---:|---:|---:|
| 10 | 10 | 5 | 3 |

The five in-scope INR/English documents are the two Agami digital templates
and the three AyonPal fictional-bank layouts. The five Bankstatemently documents are retained as route-only
evidence: they cover foreign currency, credit-card, Dutch, bilingual
multi-currency, and French cases outside the current extraction scope.

No record in this manifest is unseen. All 10 PDFs were already present in the
checksum-verified public corpus and have `previously_counted: true`. This avoids
recounting prior evaluation material as a new blind set. The resulting shortfall
is ten PDFs relative to the 20-PDF target and zero genuinely new families.

The three AyonPal records point to exact independent row fields in
`scripts/fixtures/independent_statement_labels.json`; those labels were checked
against native PDF text and representative renders. The Astra final row remains
geometry-unverified as documented in `PUBLIC_STATEMENT_LABEL_AUDIT.md`. Agami's
publisher JSON is available but is marked untrusted because the independent
printed-balance audit found defects in every digital identity. Bankstatemently
has no INR extraction gold here because these are routing cases.

Five families are frozen in the manifest for future tuning. That freeze is
prospective only: the files were previously inspected, so it is not a fresh
blind holdout. No private, accidentally exposed, credential-gated, paid, or
real customer statement was added. Search candidates that duplicated Agami,
contained redacted/private data, supplied images rather than PDFs, or lacked
reuse permission were excluded.

The existing Dhrumil table and line PDFs have independently checked row labels,
but their repository does not specify a redistribution licence. They remain
outside this legally reusable manifest; the same applies to public educational
or demonstration PDFs whose availability did not establish reuse rights.

## Bounded public-source search

I inspected 20 plausible source pages or repositories on 19 September 2026.
The list below records the disposition so an excluded lead is not later
mistaken for a new holdout.

| Candidate | Evidence | Disposition |
|---|---|---|
| [AyonPal parser](https://github.com/AyonPal/bank-statement-pdf-parser) | MIT; synthetic PDFs | Existing corpus; already counted |
| [Bankstatemently benchmark](https://github.com/bankstatemently/bank-statement-parsing-benchmark) | MIT; synthetic PDFs | Existing corpus; already counted |
| [AgamiAI dataset](https://huggingface.co/datasets/AgamiAI/Indian-Bank-Statements) | Apache-2.0; synthetic Indian statements | Existing corpus; already counted |
| [poojarajendran clone](https://huggingface.co/datasets/poojarajendran/Indian-Bank-Statements) | Dataset card says duplicate of Agami | Duplicate; excluded |
| [Priya-rk clone](https://huggingface.co/datasets/Priya-rk/Indian-Bank-Statements) | Dataset card points to Agami repository | Duplicate; excluded |
| [Akashved dataset](https://huggingface.co/datasets/Akashved/Indian-Bank-Statements) | HF bank-statement listing; Agami family | Duplicate/identity unverified; excluded |
| [waseem13 dataset](https://huggingface.co/datasets/waseem13/Indian-Bank-Statements) | HF bank-statement listing; Agami family | Duplicate/identity unverified; excluded |
| [shashankshingare dataset](https://huggingface.co/datasets/shashankshingare/Indian-Bank-Statements) | HF bank-statement listing; Agami family | Duplicate/identity unverified; excluded |
| [Riteshwadge dataset](https://huggingface.co/datasets/Riteshwadge/Indian-Bank-Statements) | HF bank-statement listing; no distinct PDF provenance established | Unverified; excluded |
| [tamalika04 clone](https://huggingface.co/datasets/tamalika04/Indian-Bank-Statements) | Dataset page identifies Agami-style statement files | Duplicate/identity unverified; excluded |
| [Panhapich table detection](https://huggingface.co/datasets/Panhapich/bank-statement-detection) | MIT; embedded PNGs in parquet, no PDFs or transaction gold | Image-only; excluded |
| [Panhapich structure recognition](https://huggingface.co/datasets/Panhapich/bank-statement-structure-recognition) | MIT; images and YOLO cell labels | Image-only; excluded |
| [Thoughtworks document benchmark](https://huggingface.co/datasets/thoughtworks/document-processing-benchmark) | Bank subset is Agami; normalized benchmark rows | Duplicate; excluded |
| [roma2025 synthetic-table-bench](https://huggingface.co/datasets/roma2025/synthetic-table-bench) | Synthetic table PDFs, mixed financial document classes | Bank subset/provenance and reuse terms not sufficient for row gold; excluded |
| [sebastienrousseau bankstatementparser](https://github.com/sebastienrousseau/bankstatementparser) | Apache-2.0; generator script for synthetic UK PDFs | No committed source fixture to audit; do not generate variants |
| [Techno-Tut extractor](https://github.com/Techno-Tut/financialstatement-data-extraction) | README says `data/` PDFs are redacted because they contain PII | Explicitly private/redacted; excluded |
| [fifoa-labs banking-statements](https://github.com/fifoa-labs/banking-statements) | MIT code; real statements kept under private-data | Private fixture path; excluded |
| [Dhrumil samples](https://github.com/DhrumilShah69/bank-statement-processor) | Synthetic table/line/scan PDFs; no publisher redistribution licence | Existing files, license unclear; excluded from reusable set |
| [RasterLift sample output](https://www.rasterlift.com/sample-output) | Synthetic PDF and reviewed CSV | Existing file, no open redistribution licence verified |
| [UWS educational sample](https://www.uws.ac.uk/media/4168/sample-bank-statement.pdf) | Public educational PDF | Existing file, public access does not grant reuse; route evidence only |

The search therefore adds zero new PDFs and zero new families. It does not
justify treating clones or generated variants as independent layouts.

## Independent AyonPal gold audit

The three AyonPal label sets were rechecked from the printed PDFs with PyMuPDF
text, rendered page images, and page geometry, without using the application
parser. Coverage was:

| Case | Rows | Date | Description | Amount | Direction | Balance | Reference | Page | Rectangles | Arithmetic |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Astra | 10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 10/10 | 9/10 | 10/10 |
| Meridian | 20 | 20/20 | 20/20 | 20/20 | 20/20 | 20/20 | 20/20 | 20/20 | 18/20 | 20/20 |
| Northstar | 24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 | 24/24 |

The only observed label defects were geometry: labels for the final row on each
page of Meridian and the final Astra row use a normalized rectangle whose
bottom is below the page boundary. Native text tokens for the labelled fields
were found, and all three running-balance chains recompute exactly to the
printed closing balance. The Astra final-row visual overlap between the debit
and balance remains unresolved, so that row is not treated as fully verified.

Evidence files used for this check were the three source PDFs under
`Docs/public-bank-statements/03-independent-indian-samples/` and these rendered
pages under `/tmp/accounting-statement-corpus/rendered/interpretation-public/`:

- `astra-premier-checking-jan-2026-1.png`
- `meridian-salary-account-feb-2026-1.png`
- `meridian-salary-account-feb-2026-2.png`
- `northstar-business-current-mar-2026-1.png`
- `northstar-business-current-mar-2026-2.png`
- `northstar-business-current-mar-2026-3.png`

The manifest uses scorer-relative PDF paths (`../../Docs/...`) and inlines the
three checked AyonPal gold cases under `gold`; `_manifest_records` loading,
PDF existence, and SHA-256 checks passed for all ten records.

## Native benchmark trial

The native benchmark was run locally with no external model or paid provider:

`var/interpretation-trial/public-results.jsonl`

Inventory reported 10/10 present PDFs, 10 unique hashes, 10 families, and 10
statement groups. The run routed 5 documents to `ai` and 5 to `reject`.
All five Bankstatemently routing cases rejected as expected, with
`unsupported_currency` on all five and `unsupported_credit_card` additionally
on BSB-002. Both Agami cases routed to `ai`, with source/evidence reasons such
as `ambiguous_financial_row`, `invalid_balance`,
`printed_summary_mismatch`, and `running_balance_mismatch`.

The three AyonPal documents also routed to `ai` rather than their labelled
`local` route. Reasons included `needs_ocr`, `unresolved_table_content`,
`unresolved_date_content`, and `unresolved_diagonal_text`; this is consistent
with their decorative backgrounds and remains a routing result, not a change
to the independent gold. No document was an incorrect accepted result, and
there were zero `known_incorrect_accepted` documents.
