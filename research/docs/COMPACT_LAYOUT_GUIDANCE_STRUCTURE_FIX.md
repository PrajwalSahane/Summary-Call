# One-call structural guidance — 21 September 2026

## Workflow and root cause

Readable digital statements should use native extraction first, then one compact
model request to explain unfamiliar structure, followed by library extraction.
The previous guidance contract could rename provisional columns but could not
correct a wrongly merged heading. Candidate discovery also missed alphanumeric
account identifiers, unfamiliar document titles and detached footer text. Valid
model interpretations therefore still failed native reassembly.

The fix extends the existing shared evidence contract and parser. It does not add
a second transaction extractor or per-bank templates. Removing source ownership,
coverage or reconciliation checks would allow plausible interpretations to lose
financial evidence; those checks remain required.

## Implementation

- Supply source heading-token IDs, relative alignment and up to three complete
  sample rows. The model can map every heading token to a role, correcting merged
  or split provisional cells. A fixed-key schema requires complete coverage.
- Recalculate physical boundaries on each page from the bound heading words and
  body alignment. Preserve shifted margins, wrapped descriptions and explicit
  continuation text through the existing assembler.
- Discover structurally delimited account identifiers and source-bound titles.
  A fixed-key title map requires a classification for every original word,
  including organization descriptors and report-title words. Institution-name
  words must form one contiguous source span; the model cannot invent a name.
  General document candidates cannot replace or shorten source values.
- Recognize and verify printed pagination locally. Allow a model to classify only
  locally discovered, detached nonfinancial footer/title candidates as page
  disclosures. Transactions and totals cannot be hidden with this classification.
- Keep one guidance request, no retry, four-layout/24-KiB/1,536-output-token bounds,
  cancellation, source evidence, Decimal arithmetic, conflicts, financial coverage,
  printed totals and posting validation. Failed guidance usage remains accounted
  for when whole-document fallback follows.

Prompt/schema version: `compact-structure-v9`. No dependency, database migration,
public transaction contract or billing-unit change. The feature remains disabled
by default. The user's enabled flag needs no additional configuration; restart
the backend and processing worker to load the changes.

## Evaluation scope and limitations

The final live run uses the configured `google/gemma-4-31b-it` through OpenRouter.
It contains 225 hash-unique synthetic PDFs: the prior 180-case regression set,
44 newly generated variants in five existing families, and a merged-heading
two-page regression. Six generated duplicates were excluded before any requests.
New variants are new values and dates, not independent new layout families.

The runner measures native extraction plus live guidance. It records full-AI
fallback decisions without executing full-AI extraction. Consequently this run
does not establish full-pipeline token or cost savings. Exactness means exact on
available frozen labels; fields without labels remain unverified.

## Final live results

| Group | Exact valid documents |
|---|---:|
| All 225 PDFs, 130 labelled valid | **124/130 (95.4%)** |
| Prior 180-PDF corpus | 99/105 (94.3%) |
| 44 nonduplicate new variants | 24/24 (100%) |
| Merged-heading regression | 1/1 |
| Same 20 valid PDFs used in the prior v4 comparison | **17/20 (85%), previously 12/20 (60%)** |

The matched comparison improved **25 percentage points**. Native-only parsing
accepted none of these deliberately difficult valid fixtures. This does not
describe native performance on the broader workload, where 492 accepted results
were preserved separately.

There were **205 guidance requests, at most one per PDF**, with no automatic
retry or executed full-AI request. The six valid failures were three PDFs marked
`needs_ocr` before guidance and three HTTP 429 provider rejections. No accepted
valid fixture had incorrect available labels. Of 95 negative fixtures, 88 followed
the expected route, one rejected an unsupported date convention instead of taking
AI fallback, and six source-omission fixtures were unexpectedly accepted as
described below. The raw negative failures keep the release gate false.

Median assisted-document latency was **3.188 seconds**. Known requests consumed
451,274 tokens, with a median of 2,240.5 tokens; usage for the three HTTP 429
responses was unavailable, so total tokens are **unknown**. Serialized successful
request envelopes ranged from 11,011 to 22,666 bytes (median 14,082.5), under the
24-KiB bound. All frozen application-code hashes matched after the run.

The final run's reported cost was **$0.35054050**, with **$1.14618850** charged or
reserved including its three unknown-cost requests. Across every authorized run,
reported charges total **$0.89876961** and charged/reserved usage totals
**$3.55092961**, below the original $5 cap. The difference is conservative
reservation, not a measured provider charge.

## Remaining evidence limits

Some negative fixtures remove an equal debit and credit before rendering the PDF.
Where the remaining printed rows reconcile and there are no independent printed
totals/counts, that upstream omission is not observable in the PDF. These cases
remain labelled negative and all unexpected acceptances remain in the raw report;
they are not silently relabelled or removed. Coverage tests separately reject
omission of financial cells that actually exist in the PDF.

The required 20 independently manually verified statements across five
independently sourced families are still unavailable. Independent release and
paired savings gates remain unmet. This is regression evidence, not a claim of
universal bank support or production-wide accuracy.

The same original $5 aggregate budget covers all live development and verification
runs. Confirmed costs and reservations for six historical uncertain requests are
both retained; missing provider usage is never reported as measured zero. An
intermediate v8 run was stopped after 74 documents because optional source-word
selection truncated institution names. Its results are retained, and one full
request reservation covers the interrupted attempt. The final fixed-key contract
requires explicit classification of every title word.

## Preservation and upload checks

All **492 previously accepted native documents** matched historical metadata,
transactions, descriptions, references, ordering, duplicate multiplicity, summaries
and source evidence. Rectangle coordinates were compared as exact Decimal values
to normalize JSON numeric representation only. This includes the 88-page HDFC
767-row reversal statement and the 500-page/10,000-row boundary case.

The actual upload extraction function processed the merged-heading PDF with
**one live guidance request, zero full-AI calls and two correct transactions**.
The six-page Agami regression yields 162 source-bound transactions with one call;
its 20 printed balance contradictions remain visible and block posting. A complete
extraction requiring review does not count as valid financial acceptance.

Final checks: **915 backend tests passed** in 229.73 seconds against explicit
disposable PostgreSQL, followed by **50 structural boundary tests** covering the
additional omitted/invented/noncontiguous title-role cases. Ruff and diff checks
passed. Frontend lint, **42 tests**, and the production build passed; the main
bundle remained 422.92 kB / 140.21 kB gzip. Paid providers were mocked in automated
tests. The disposable database was removed. The live benchmark used only audited
synthetic files and the user's explicitly authorized existing credential.

Final numeric results and checks are recorded in
[COMPACT_LAYOUT_GUIDANCE_STRUCTURE_RESULTS.json](COMPACT_LAYOUT_GUIDANCE_STRUCTURE_RESULTS.json).
Private manifests, per-document results and source/model diagnostics are retained
under `var/layout-guidance/structure-2026-09-21/`.
