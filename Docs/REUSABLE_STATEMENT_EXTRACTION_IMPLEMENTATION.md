# Reusable statement extraction implementation

Implemented locally on 1 October 2026. The `recipe_first` strategy extracts transactions with the existing native parser, learns reusable column rules when necessary, and retains one bounded LLM summary request for each newly processed statement. It does not fall back to whole-document AI transaction extraction.

The workflow requires every source row and its evidence to survive extraction while keeping provider spending tied to statements and unfamiliar formats. Removing the summary stage would lose the requested independent extraction of document details. Removing source and financial checks would allow incomplete or misclassified statements into posting.

## Activation

The project default is now `config_first` for [saved pdfplumber configurations](SAVED_PDF_CONFIGURATIONS.md). Set `BANK_EXTRACTION_STRATEGY=recipe_first` in the application environment and restart to opt in. Setting it back to `library_first` restores the prior routing. No production configuration or database was activated during this implementation.

Normal database initialization creates the recipe, provider-attempt and recipe-review audit tables. They have row-level security enabled and no public grants; the existing application database role must perform initialization. Candidate recipes, source evidence and provider responses are company-scoped. Only reviewed, sanitized format rules can be reused across companies.

The separate `recipe_first` route described here remains opt-in. After verification and explicit user approval, `config_first` became the project default.

## Processing and cost limits

| Situation | Summary requests | Recipe requests | Whole-document transaction AI |
| --- | ---: | ---: | ---: |
| Known format, new statement | 1 | 0 | 0 |
| Existing native parser already handles the format | 1 | 0 | 0 |
| Unfamiliar format needing a recipe | 1 | 1, plus at most 1 repair | 0 |
| Matching recipe fails structural checks | 1 | At most 1 repair | 0 |
| Exact successful replay, same company/model/engine | Cached | Cached where applicable | 0 |

The evidence scanner reads all pages locally. Summary fields can appear in the middle of a document. Repeated identical metadata is deduplicated for the model while source bindings remain available. Printed page totals and carry-forward figures remain subject to local parsing and validation instead of being repeated in the summary request.

The retained summary stage classifies source-bound account number, holder, bank, branch, IFSC, currency, statement period, opening and closing balances, debit and credit totals, and printed counts where present. Application code reads the selected values with Decimal arithmetic, including DR/CR signs. Missing fields remain missing. Conflicting values cannot be silently overwritten to make balances reconcile.

Each serialized provider request, including its schema and instructions, is capped at 24 KiB. Output is capped at 2,048 tokens for summary and 1,536 for recipe classification. There are at most four distinct header variants and 64 distinct document evidence groups per request. Excess evidence produces a review/failure condition; it does not start a sequence of page requests. These are byte and output-token ceilings, not a guarantee of a specific input-token count or rupee price. The original plan's proposed input-token budgets were not substituted for measured provider tokenization.

Provider-reported usage is recorded for every stage. Unknown usage remains unknown. A durable reservation is committed before dispatch, and automatic provider retries are disabled for these calls. A completed response is reused for the identical source, company, engine, provider, model and stage. An unresolved in-flight reservation stops redispatch. A known failed attempt can be retried by a fresh admitted job; restarting the same worker job cannot silently charge again. Repeated learning of the same structure in one company is protected by a database advisory lock. A competing upload that cannot acquire the lock fails for retry rather than waiting indefinitely.

Retaining a mandatory summary means annual LLM spending still grows with the number of distinct statements. CPU and storage also grow with pages. This implementation removes repeated transaction extraction charges; it does not establish profitability for unbounded annual usage.

## Recipe behavior and review

Recipes contain an immutable content hash, parser compatibility version, heading signatures, separate column roles, amount convention, optional heading groups and normalized column geometry. They contain no account numbers, names, transaction amounts, source word IDs, row counts or page counts. Fresh source IDs and table boundaries are bound for every PDF.

Row assembly, wrapped descriptions, supported continuation handling, money parsing, source coverage and financial validation remain in the existing shared parser. The model supplies declarative classifications, never executable code. A new unsupported shape still requires a parser extension and tests. More pages containing an already supported shape require no recipe change; a genuinely new continuation shape is checked as new evidence.

A learned recipe starts as `candidate` and may be reused within its owning company, with posting blocked. Promotion to `verified` requires an operator to record source comparison of at least three distinct statements, including one single-page and one multiple-page statement. The operator must check all fields, including descriptions and references, not merely arithmetic. The promotion command verifies the review record's structure; it cannot prove that a human actually performed the comparison.

Use independently reviewed real statements before sharing a format. The automated fixtures described below are not promotion evidence. Prepare a private JSON review file containing entries of this shape:

```json
[
  {
    "source_hash": "<64 lowercase hexadecimal characters from the source PDF>",
    "pages": 1,
    "source_checked": true,
    "notes": "Describe the source comparison and any printed discrepancies."
  }
]
```

Supply at least three qualifying entries. Set `ACCOUNTING_RECIPE_DATABASE_URL` explicitly to the intended registry database, then run:

```sh
uv run python -m scripts.review_statement_recipe \
  --company COMPANY_ID --recipe RECIPE_ID --status verified \
  --reviewer REVIEWER_ID --reviews /path/to/private-reviews.json
```

Use the same command with `--status disabled` and omit `--reviews` to stop future matching. Both actions create audit events. Saving an identical disabled recipe cannot reactivate it. Promotion does not rewrite already stored validation reports: re-upload the statement under a new job to obtain a fresh report using the verified recipe. Successful summary evidence for the identical PDF is reused.

Complete extraction with contradictory printed balances reaches review with posting blocked; it does not trigger another extraction attempt. Blank or zero failed activities remain visible as nonposting source records, and still participate in source-order and balance checks. Transaction IDs and cheque numbers are retained separately. Rechecking balances cannot clear a missing summary or recipe-verification block. Structurally incomplete extraction fails without importing a partial transaction list.

## Verification

No live provider requests, production database, production credentials or live Tally company were used. Database integration tests ran against an explicitly supplied disposable PostgreSQL instance. No dependencies were added.

The implementation tests cover company isolation, generic verified sharing, promotion and disable, immutable recipe matching, concurrent learning, durable call reuse, explicit retry versus worker replay, failed activities, posting guards, source binding, DR/CR, summary failure, summaries in middle pages and bounded repeated page totals. The existing application suite also exercises review, authorization, posting, parser and billing boundaries.

The synthetic capacity run learned one format and rebound it across the following PDF sizes. Every date, description, amount, balance, transaction ID and cheque number matched the generated source truth, and the local contract passed. Timings are single local runs; meanings were supplied by deterministic test labels rather than a live model.

| Pages | Rows | Evidence preparation | Row assembly | Summary request bytes |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 0.056 s | 0.049 s | 4,297 |
| 2 | 6 | 0.090 s | 0.079 s | 4,297 |
| 10 | 30 | 0.340 s | 0.346 s | 4,299 |
| 100 | 300 | 3.243 s | 3.557 s | 4,301 |
| 500 | 1,500 | 16.588 s | 22.149 s | 4,303 |

These figures demonstrate page-count reuse and bounded summary input for the tested structure, not production latency, universal format coverage or live-model accuracy. The existing 500-page, 10,000-record and worker-timeout limits remain. This change does not add scan/OCR learning or arbitrary-size streaming.

Two existing public regression PDFs now reach local review without full-document AI: Type 1 has 165 transactions, and Type 2 has 160 transactions plus one printed failed activity. Their remaining reasons are printed-total and running-balance discrepancies. They are regression examples, not an independently audited accuracy benchmark.

Frontend lint, all 43 frontend tests, production build and bundle check passed. Startup JavaScript is 422.92 kB (140.21 kB gzip); the Review chunk is 57.72 kB (18.06 kB gzip). Python lint passed, and the final full Python suite passed all 929 tests in 232.02 seconds with the disposable database enabled. The implementation-specific test file accounts for 13 of these tests. `git diff --check` passed. The disposable test database was removed after verification.

## Implementation locations

- `accounting/recipe_extraction.py`: bounded stages and routing orchestration.
- `accounting/statement_recipes.py`: immutable rules, matching, registry, locks and durable provider attempts.
- `accounting/statement_hints.py` and `accounting/statement_guidance.py`: source evidence and bounded classifications.
- `accounting/local_statement.py`, `accounting/local_contract.py` and `AI/statement_math_validator.py`: shared assembly, completeness and financial checks.
- `accounting/bank_extraction.py`, `accounting/bank_review.py` and the existing Review screen: upload, review and posting protections.
- `tests/test_statement_recipes.py`: implementation-specific regression and database tests.
