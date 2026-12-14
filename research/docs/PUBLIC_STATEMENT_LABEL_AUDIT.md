# Public statement label audit

Audited 15 September 2026 from the eight released MIT fixture PDFs in
`/tmp/accounting-statement-corpus`, with PyMuPDF 1.27.2.2 text extraction and
first-page renders. No production parser, OCR, LLM, paid API, or customer
document was used. The machine-readable labels are in
[`scripts/fixtures/independent_statement_labels.json`](../scripts/fixtures/independent_statement_labels.json).

## Frozen fixture decisions

| ID | Bank / layout family | Pages | Text layer | Currency / language | Rows | Expected route | Evidence |
|---|---|---:|---|---|---:|---|---|
| `astra-premier-checking-jan-2026` | Astra National Bank / AyonPal Astra | 1 | digital | INR / English | 10 | local | Indian retail checking; one account; deposit/withdrawal/balance table |
| `meridian-salary-account-feb-2026` | Meridian Urban Bank / AyonPal Meridian | 2 | digital | INR / English | 20 | local | Indian salary savings account; one account; repeated table on page 2 |
| `northstar-business-current-mar-2026` | Northstar Cooperative Bank / AyonPal Northstar | 3 | digital | INR / English | 24 | local | Indian business current account; one account; repeated table pages |
| `bsb-001` | Straits Capital / Bankstatemently basic | 3 | digital | SGD / English | - | reject | Foreign currency and Singapore account; no INR extraction labels added |
| `bsb-002` | Liberty National Bank / Bankstatemently basic | 4 | digital | USD / English | - | reject | Credit-card statement, not a supported bank deposit statement |
| `bsb-003` | Continental Trust N.V. / Bankstatemently basic | 3 | digital | EUR / Dutch | - | reject | Dutch-language statement and foreign currency |
| `bsb-004` | Silk Road Banking (Hong Kong) / Bankstatemently basic | 5 | digital | HKD + foreign currency / English-Chinese | - | reject | Chinese bilingual business portfolio and multi-currency balances |
| `bsb-005` | Harbour Bank Canada / Bankstatemently basic | 2 | digital | CAD / French | - | reject | French-language Canadian business statement and foreign currency |

The three AyonPal PDFs are synthetic Indian English INR examples with one
masked account each. Their released JSON snapshots were fetched at AyonPal
commit `c781b5fd41126dedc124dd9e5bc80016038bea5b`, then cross-checked against
the printed table. The labels include canonical `DD/MM/YYYY` dates, positive
decimal amounts, direction, balance, narration, references, page number, and
normalized source rectangles. Snapshot SHA-256 values are recorded in the
cache acquisition log; the PDF and label paths and PDF SHA-256 values are in
the JSON manifest.

The five Bankstatemently PDFs are synthetic MIT fixtures at commit
`dd6803b3e9e4d827a54ebbdbb3bee801dade5547`. They are deliberately retained as
route evidence only. Their transaction rows are not copied into this gold
file because they are outside the current English Indian INR single-account
scope; this prevents unsupported currency, language, card, or portfolio
content from becoming misleading row gold.

## Rendering evidence

First pages were rendered independently to:

`/tmp/accounting-statement-corpus/rendered/independent/ayonpal-astra-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/ayonpal-meridian-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/ayonpal-northstar-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/bankstatemently-bsb001-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/bankstatemently-bsb002-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/bankstatemently-bsb003-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/bankstatemently-bsb004-1.png`

`/tmp/accounting-statement-corpus/rendered/independent/bankstatemently-bsb005-1.png`

All eight PDFs have usable text layers; none is a scan. The AyonPal table
rows are visually legible. Bankstatemently pages show the expected foreign,
credit-card, bilingual, or French evidence used for rejection.

## Agami identity check

The four Agami directories must not be grouped solely by numeric ID. Comparing
all 100 JSON pairs independently produced:

- `Digital_Type1` versus `Scanned_Type1`: 100/100 exact JSON matches,
  including identity and transactions.
- `Digital_Type2` versus `Scanned_Type2`: 100/100 exact JSON matches,
  including identity and transactions.
- `Digital_Type1` versus `Digital_Type2`: 0/100 identity matches.
- `Scanned_Type1` versus `Scanned_Type2`: 0/100 identity matches.

Therefore the Agami corpus has 200 underlying statement groups (100 Type1 and
100 Type2), each represented by a digital/scanned rendering pair. The benchmark manifest groups those paired renderings together, including
when assigning development and held-out identities.

## Source links and licence caveats

- [AyonPal bank-statement-pdf-parser](https://github.com/AyonPal/bank-statement-pdf-parser), MIT; its README identifies the sample PDFs and parsed snapshots as synthetic.
- [Bankstatemently bank-statement-parsing-benchmark](https://github.com/bankstatemently/bank-statement-parsing-benchmark), MIT; its README identifies the released basic set as synthetic and fictional.

These labels are frozen for evaluation and should not be expanded with the
unsupported Bankstatemently transaction rows unless the parser scope changes.

## Correction and independent source checks (19 September 2026)

The frozen AyonPal labels and their history are retained. A native text layer
is present in all three AyonPal PDFs, but their decorative raster background
and watermark assets can make a raster detector report `needs_ocr`; that signal
does not establish that the statement body is scanned. The Astra first-page
render also has an unresolved final-row geometry issue: the printed debit
`77,028.81` appears to run into the printed balance `99,242.99`. The final Astra
row is therefore marked **unverified** for source geometry until a direct
native-text/render comparison resolves the overlap. This is an evidence status,
not a declaration that the frozen label is incorrect.

An independent PDF-only arithmetic audit of all 200 Agami digital PDFs is
recorded in [`Docs/DYNAMIC_SOURCE_AUDIT.json`](DYNAMIC_SOURCE_AUDIT.json) and
is reproducible with
`PYTHON_DOTENV_DISABLED=1 UV_CACHE_DIR=/tmp/accounting-uv-cache uv run --frozen python scripts/audit_public_statement_sources.py`.
The audit reads PyMuPDF word coordinates and printed values, uses no OCR,
provider, parser, or publisher transaction JSON, and records each PDF SHA-256.
Opening-anchored cumulative comparison reports 27,893 mismatch events (Type1:
14,241; Type2: 13,652), which includes propagated drift after an earlier bad
printed balance. The independent adjacent comparison resets its anchor to each
printed balance after checking that row and reports 3,899 mismatches (Type1:
1,977; Type2: 1,922); all 200 files have at least one adjacent mismatch. The
first mismatch is retained per file in the JSON evidence. The 277 rows without
a printed amount are all independently associated with nearby `FAILED` text;
they are excluded from arithmetic rather than silently treated as zero-value
transactions. Any publisher-derived Agami balance or row-level fields should
therefore be treated as **unverified** for printed financial correctness,
while the source audit remains reproducible evidence of the printed PDFs.
