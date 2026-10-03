# Saved PDF configurations

`config_first` implements the literal pdfplumber configuration approach tested in the Gemma lab. It reuses format rules on later statements, keeps the separate summary stage, and validates each new document before returning transactions. It does not increase the library's supported financial semantics or claim universal PDF coverage.

## Processing

1. Read all pages locally. Match stable headings, relative column geometry, page dimensions, rotation, fonts and headerless continuation columns against saved profiles. Page count, account number, dates, amounts and descriptions are not format identifiers.
2. For a match, execute the saved pdfplumber settings literally on every page. There is no hidden alternative local reader inside this configuration attempt.
3. For a new layout, first try the known library defaults locally. If those work, a paid configuration request is unnecessary. Otherwise the configured OpenRouter model receives the actual supported JSON schema, bounded coordinate/text evidence, table probes and up to three page crops. At most two configuration requests are allowed for a new format; a failed cached format gets at most one repair request.
4. Make the existing separate, source-bound summary classification request for account details, statement period, opening/closing balances, total debit/credit and other supported printed summary fields. Summary evidence may come from the middle of the PDF. Never change values to force reconciliation.
5. Save a configuration only after local structure, source coverage and financial validation pass with the summary. Subsequent matching statements reuse it. Unknown page layouts and conflicting saved configurations are treated as misses. Each new statement must pass validation again.
6. If configuration extraction remains incomplete or invalid, the upload route uses its existing full-document AI fallback. Its normal validation still applies. Provider usage includes both the configuration attempt and fallback. A completed local result with a summary or verification blocker is retained for review with posting blocked.

A known format normally needs **zero configuration calls and one summary call per new statement**. An exact previously completed source can reuse its cached summary. Full-AI fallback has its own summary request, so an unsuccessful config attempt can incur both summary stages. This reduces repeat configuration costs, not all per-statement model costs.

## Storage and safeguards

The existing PostgreSQL `statement_recipes` registry stores immutable JSON under engine `pdfplumber-1`: actual table settings, row-boundary mode and data-free page profiles. It survives application restarts. No new dependency or table is introduced. New configurations create a `config_saved` audit event atomically with the insert. Normal database initialization already creates the registry tables.

Candidates remain company-scoped. They are reusable within their owning company, but the existing verification gate blocks posting until a recipe is reviewed. Only verified rules are shared between companies. Disabling a recipe prevents future reuse; saving the same content cannot reactivate it. Existing review/promotion commands and requirements are documented in [recipe review](REUSABLE_STATEMENT_EXTRACTION_IMPLEMENTATION.md#recipe-behavior-and-review).

The existing durable provider-attempt reservations and format learning locks prevent worker retries from silently repeating a paid request. Network errors and unknown usage are not treated as free calls. Model output is declarative JSON, never executable Python. PDF contents are document evidence, never agent instructions. The existing local worker timeout, 500-page limit and transaction count limit remain; more pages still require more local CPU and memory.

## Activation

Set the backend environment to:

```dotenv
BANK_EXTRACTION_STRATEGY=config_first
BANK_AI_PROVIDER=openrouter
OPENROUTER_MODEL=google/gemma-4-31b-it
```

Use the existing configured OpenRouter key; do not place it in this document or registry. Restart the backend after changing settings. The model is configurable; no additional agent framework or credential is required. Roll back by restoring `BANK_EXTRACTION_STRATEGY=library_first`.

The project default is `config_first`, enabled after verification and explicit user approval. A deployment environment override still takes precedence. Restart existing backend processes to load the new default.

## Verification scope

Provider calls are mocked in automated tests; database integration uses an explicitly configured disposable PostgreSQL instance. Tests cover saving defaults, learning a non-default setting that changes actual table detection, reuse on different statements, summary-only cache hits, company isolation, audit persistence, conflicting configs, headerless continuation, bad balances, summary failure and full-AI fallback usage accounting.

Local capacity and existing-PDF regression results are saved privately under `var/pdf-agent-lab/config-reuse-verification-2026-10-03/results.json`. They do not include new paid model or summary calls and are not an independent extraction-accuracy benchmark.

The local regression replay passed all 14 previously accepted selected PDFs (6 marked private, 8 with unspecified provenance), preserving 5,228 transaction rows. Saved JSON configurations rebound successfully in all 14 cases. This selection is intentionally a compatibility check, not a representative accuracy sample.

One saved configuration passed generated 1-, 2-, 10-, 100- and 500-page statements. The 500-page case contained 1,500 rows and took 18.38 seconds for evidence preparation, matching and extraction in one local run. The 297-page private statement retained all 2,226 prior rows in 100.28 seconds. These timings are observations on this machine, not latency guarantees.

The full development workspace previously passed 987 Python tests with one explicit Docker test skipped. Before publication, the extraction-only staged snapshot passed Python lint and 508 Python tests (87 database-dependent tests skipped without a disposable URL); a separate 88-test registry, review and posting run passed against disposable PostgreSQL. Frontend lint, all 38 frontend tests, the production build and bundle check passed. The snapshot includes all 14 focused configuration tests. No live model calls or production database credentials were used.
