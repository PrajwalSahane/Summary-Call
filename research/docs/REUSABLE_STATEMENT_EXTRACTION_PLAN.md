# Reusable bank statement extraction plan

Original implementation proposal, 1 October 2026. See [implementation and verification status](REUSABLE_STATEMENT_EXTRACTION_IMPLEMENTATION.md) for the delivered scope, measured limits and activation instructions.

The upload workflow will extract transactions locally using a verified recipe for the PDF format. Every newly processed statement will still have one bounded LLM summary call for its own balances, debit and credit totals, and account details. An unfamiliar format may require an additional call to create a recipe. More pages must increase local processing work without creating more transaction extraction calls or changing the format identity.

This updates the earlier zero-provider-cost proposal in [the research report](BANK_EXTRACTION_RND_20261001.md): the user explicitly wants the summary call retained. LLM spending therefore still scales with statement count, plus newly learned or repaired formats. It should not scale directly with transaction count or repeated pages of an established format.

## Workflow and acceptance requirements

The required workflow is upload, recognize or learn a format, extract every page, extract document details through the summary call, validate, and open the existing review screen. The result must retain source evidence and existing company authorization, exact decimal arithmetic, audit events, revisions, and posting idempotency.

An accepted recipe must work with different account holders, months, balances, transaction counts, and page counts for the same supported structure. A new continuation structure is a genuine format extension, even if it first appears in a longer statement. Never infer an unobserved continuation rule from the page count alone.

Separate extraction completeness from financial reconciliation. A complete statement whose printed numbers contradict each other goes to review with posting blocked; it does not trigger repeated extraction. Missing rows, unknown page content, or unbound summary values also block completion, but must have distinct reasons visible to the user.

## Processing sequence

1. Apply the existing upload authorization and file checks. Assign a source hash inside the company scope and reuse an already completed result for an identical document only under existing duplicate-import rules. Pin parser and recipe versions for the job.
2. Read every page locally, recording words, coordinates, physical table boundaries, and source IDs. Discover transaction regions, metadata blocks, summary candidates, and page structure variants. Retain all source evidence privately. Render only selected regions when needed.
3. Find candidate recipes using structural features, then verify their applicability to every transaction region. If no verified recipe matches, try the existing primary native parser. A complete native result can proceed without a learning call. Otherwise learn one candidate recipe from representative evidence.
4. Extract transactions locally using the selected rules and carry unfinished rows across page boundaries. Build a coverage record for every page and every financial region.
5. Make the summary call from bounded source blocks found during the local scan. For a known recipe, this call can overlap local row assembly after its evidence is ready. It returns statement-specific metadata and printed financial details, with source references.
6. Bind summary results to the PDF, normalize amounts with the existing money parser, and run the shared financial validator on the complete transaction stream. Preserve printed and computed values separately.
7. Save the extraction, its exact recipe version, summary evidence, validation results, and usage. Continue through the existing company mappings and review/posting workflow.

The new route must have no automatic whole-document LLM transaction fallback. Keep the existing route behind its current configuration during rollout; introduce one explicit strategy selection for this route rather than a collection of independent feature switches.

## What a recipe contains

A recipe is a small declarative extraction program interpreted by the application. The LLM selects supported operations; it does not execute arbitrary generated Python. This avoids adding a separate code sandbox while allowing more expressive rules than today's column-role-only response.

| Stored element | Purpose |
| --- | --- |
| Recipe ID, immutable version, schema version, compatible parser version, verification status | Reproduce results and disable a defective version |
| Header anchors, column ordering, table-relative column positions and tested tolerances | Recognize a format and locate columns on each page |
| Supported transaction block variants and transitions | Handle cover information, repeated tables, headerless continuations, summaries, and a single-page combination |
| Row boundary, wrap, and continuation rules | Attach descriptions above or below numeric baselines and across pages |
| Date selection and money conventions | Preserve posting/value dates, split debit/credit, signed amounts, reversals, and DR/CR balance markers |
| Separate reference fields | Preserve transaction ID, cheque number, and other references without discarding one |
| Footer, carry-forward, page-total, and document-total rules | Exclude only proven nontransaction content and preserve its evidence |
| Metadata and summary block locators | Supply the current document's evidence to the summary call |
| Required invariants and validation record | State what was tested and when the recipe must stop |

Recipes must not contain account numbers, customer names, amounts, dates from a sample, fixed row counts, fixed page counts, document-wide absolute Y positions, or source IDs copied from the training document. Learning responses can refer to current source IDs; the binder converts those selections into reusable structural rules. Source IDs are assigned again for every PDF.

Start with only the operations needed by the confirmed failures: separate reference columns, row text above the date baseline, repeated headers, cross-page wrapping, and failed/zero-amount activity. Extend the shared assembler rather than create a second financial parser. If a format requires an unsupported operation, retain it for review and add that operation through a normal tested code change. Do not silently discard data to fit the recipe schema.

## Independence from page count

Match reusable blocks rather than an exact sequence of whole pages. One page may contain identity details, transactions, and a summary. A longer file may place these blocks on separate pages. Repeating a supported transaction block must not create a new format.

Use header anchors and table-relative geometry to locate columns. Recompute table tops and bottoms from the current page. Normalize for page rotation and tested scale changes; a similar bank name or approximate geometry alone is insufficient to accept a match.

Carry a bounded pending-row state between consecutive pages. Flush a transaction only when its completion is established. Preserve the original page and source spans of every fragment. Repeated headers and brought/carried-forward balances are explicit content classes, not transactions. Identical-looking legitimate transactions remain separate; suppress duplication only when the same source content was processed twice.

Every page must be accounted for, including a summary-only final page, an empty page, and a page without a repeated header. When a page uses an unsupported structure, stop acceptance of the document and record the region. At most one bounded repair may add the demonstrated variant, followed by revalidation of the full document and previously supported examples. New page count by itself never triggers learning.

The current code has a 500-page local contract, a 10,000-record import limit, and fixed worker timeouts. These are existing capacity limits, not properties of a format. The first proof must cover 1, 2, 10, 100, and 500 pages within supported row limits. Extending the product beyond those limits requires bounded page batches and transaction storage chunks, progress and cancellation, and reconciliation across the whole logical statement. Audit the upload, worker, contract, persistence, and review paths together; do not just delete the guards. Capacity failures must remain explicit and must never invoke whole-document AI. No finite service can promise arbitrary file size or constant runtime.

## The retained summary call

The summary call remains mandatory for every newly processed supported statement, including statements using a known recipe. An exact replay can reuse its own previously verified summary; another month or another customer always needs its own values.

The current summary schema has balances, period, total debits/credits, transaction count, and notes. Account metadata currently also comes from transaction extraction. Move all needed document details into the summary result: account number, holder, bank, branch and IFSC where printed, currency, statement period, opening and closing balances, debit/credit totals, and printed debit/credit/transaction counts. Preserve explicit DR/CR signs and printed account masking.

For each returned field require source IDs, the raw printed text, and a status such as found, not found, or ambiguous. Distinguish document totals, page totals, and carry-forward values. A missing printed field stays null with its status; a locally computed total is stored separately. Do not ask the model to calculate missing values or send computed totals as hints that could bias it toward an answer.

The existing summary selection uses the first two and last two pages. Replace that assumption with local discovery across all pages, using recipe locators plus the existing metadata scanner. Include identity/period blocks, opening/closing evidence, document-summary candidates, and compact first/last transaction evidence when relevant. Keep all conflicting candidates locally. Deduplicate repeated identical headers while retaining their provenance; never drop a conflicting value to fit the request.

Send compact text and layout relationships first. Where text loses a material relationship, substitute a small crop of the relevant region within the same budget. Do not attach all pages or duplicate every region as both full PDF and text. Image inputs need their own measured token accounting.

Proposed initial request ceilings are 4,096 input tokens and 2,048 output tokens for summary; 8,192 input and 4,096 output for recipe learning. These are design budgets to validate against the chosen provider, including schema/system prompt and any image/reasoning charges. Enforce actual request limits before dispatch and record provider-reported usage afterward. If sufficient evidence cannot fit, return an explicit summary-review condition instead of truncating it silently or sending successive page batches.

The model selects source evidence; application code reads its monetary values using Decimal and validates the selected label/value relationships. A value merely appearing somewhere in the PDF is not enough. Preserve disagreement between local metadata and the model as a review condition. Financial reconciliation alone cannot prove descriptions, references, account identity, or completeness.

If the summary call fails or returns unsupported evidence, keep the local extraction and expose a summary-review outcome. Do not silently accept guessed details or start full transaction extraction.

## Learning and reuse controls

Select examples after scanning the whole PDF. Include each distinct supported block shape, an ordinary transaction, wrapped or unusual rows, and representative page-boundary evidence. Keep the learning request bounded. A sample of only the first page is insufficient when other structures appear later.

Generate one candidate recipe, run it over the whole document, and check source ownership, omitted financial regions, duplicate handling, exact fields, and finances independently. Permit at most one targeted repair using the failing region and the concrete error. A pure printed arithmetic contradiction does not justify repair.

Use three lifecycle states: candidate, verified, and disabled. A candidate may produce a reviewable result for its source document but is not trusted globally after one balanced example. For initial promotion require manual source comparison and at least three independently reviewed real statements of that format, with different statement data and short/long pagination where available, plus boundary and negative-match tests. This is a proposed minimum gate, not a statistical accuracy guarantee. If continuation evidence is absent, support remains limited to demonstrated structures.

Store recipes in one versioned registry with atomic promotion and a uniqueness constraint for a learning job's structural signature. Concurrent uploads of the same unfamiliar structure should share the learning result instead of all making paid calls. Keep sample evidence company-scoped. Only sanitized generic rules can become shared verified recipes. Save the selected recipe ID/version in the existing validation report; keep old versions reproducible and allow disable/rollback without rewriting previous results.

User corrections update statement data under the existing audit and revision rules. They may become private regression examples, but do not automatically mutate a shared recipe. Avoid persisting customer values as matching anchors.

## Validation and call budgets

| Normal outcome | Summary calls | Learning or repair calls | Transaction extraction calls |
| --- | ---: | ---: | ---: |
| Known verified format | 1 | 0 | 0 |
| Existing native parser succeeds without a recipe | 1 | 0 | 0 |
| New format learned successfully | 1 | 1 | 0 |
| New format requires one repair | 1 | At most 2 total | 0 |
| Known format has an unsupported structural variant | 1 | At most 1 repair | 0 |
| Identical document reuses its completed result in the same company | 0 new | 0 new | 0 |

Each dispatched provider attempt counts against the budget, including attempts whose billing outcome is uncertain. Disable hidden transport/provider retries for these stages; a job restart must consult persisted stage results and attempt records. An explicitly retried failed job is new measured work, not a free retry. Do not call providers for unsupported/encrypted/unreadable documents before local preflight establishes eligibility.

Local checks require complete page/region accounting; exact source values, dates, descriptions and references; no lost repeated transactions; running balances; opening plus credits minus debits equals closing; printed totals and counts where comparable; and document identity consistency. Reuse the shared reversal-aware validator and retain both printed and normalized totals. Classify failed activity with blank amounts separately from posted transactions, preserve blank versus printed zero, and show it as nonpostable source activity. Unknown activity still blocks completion. Counts must document whether they include these activities.

Annual LLM cost is therefore approximately statement count times mean summary cost, plus learning and repair costs for new structures. More pages still consume local CPU and storage. Record summary and learning cost separately so a high-volume customer cannot be hidden by an overall average.

## Implementation order and completion evidence

| Step | Code responsibility | Evidence required before moving on |
| --- | --- | --- |
| 1. Correct shared extraction contracts | `statement_layout.py`, `local_statement.py`, `local_contract.py`, `local_recovery.py`, transaction adapter and review consumers | Preserve distinct references and nonpostable activity; complete arithmetic conflicts reach review without AI fallback; incomplete extraction cannot masquerade as complete |
| 2. Define and prove recipe execution | Existing geometry/row assembly, plus one cohesive recipe module | Hand-authored recipes recover the demonstrated Type 2 geometry/reference cases; identical rules work across short and long examples; no LLM needed for this proof |
| 3. Extract the bounded summary stage | `statement_metadata.py`, summary schema/prompts, Gemini/OpenRouter adapters, `bank_extraction.py` | Metadata and totals are bound to source blocks anywhere in the PDF; known formats make exactly one summary request; missing/conflicting fields stay explicit |
| 4. Add recipe learning and registry | Adapt `layout_guidance.py` and `statement_guidance.py`; persistence through the existing database layer | A candidate can be generated, repaired once, reviewed, promoted, matched, and disabled; concurrent matching requests do not duplicate learning calls |
| 5. Integrate upload and review | `bank_extraction.py`, processing/storage, existing review UI | One job retains source, recipe version, all stage usage, and review reasons; no whole-document transaction call on the new route; authorization and posting checks pass |
| 6. Prove pagination and capacity | Worker, import contracts, persistence, benchmark scripts | Recipe reuse across page counts and chunk boundaries; resource measurements; current limits stated until larger sizes pass end-to-end tests |
| 7. Pilot and promote | New route selected for a controlled set of known formats | Unseen real statements pass source comparison; usage, review rate and p95 latency are measured; rollback works |

Avoid a separate training service, vector database, model fine-tuning, or arbitrary generated-code runtime for this version. Reuse installed PDF tools, Pydantic validation, current provider clients, shared financial rules, and the existing job system. No dependency upgrade is planned.

## Test and release gates

Use distinct tests for recipe matching, extraction fidelity, summary fidelity, financial status, and cost. Freeze unseen statements before tuning a recipe. The existing research corpus contains many synthetic cases and repeated formats; its document count is not a count of independent bank layouts. Agami sources include printed arithmetic defects, so assess their extraction and review status separately from reconciliation.

The test matrix must cover single-page and multipage files; long repeated tables; headers omitted or repeated; summary in the middle; cover and summary-only pages; wrapped descriptions above/below amounts and across pages; two reference columns; reverse chronological statements; signed/DR/CR balances; failed activity; duplicate-looking legitimate transactions; missing pages/rows; changed column order; and two accounts in one PDF. Negative matches must reject structurally similar but incompatible formats. A one-page training sample cannot certify a long-file continuation rule.

Use labeled original statements for correctness. Synthetic repagination and local 1/2/10/100/500-page fixtures are useful for length invariance and performance, but must not be counted as independent real-bank accuracy evidence. Compare all fields and source spans, not just totals. Measure CPU time, peak memory, queue latency, rows/sec, token usage, storage, and review rate against the recorded baseline.

For implementation run `uv run ruff check .`, `uv run pytest`, and the relevant frontend lint, test, and build checks. Database tests require an explicit disposable `ACCOUNTING_TEST_DATABASE_URL`; no production credentials or live Tally tests. Provider budget tests use mocked adapters by default; any live evaluation records actual attempts and usage separately.

Release requires zero known incorrectly accepted documents in the reviewed test set, preserved existing supported behavior, verified source and financial checks, exactly one summary call on known successful formats, no automatic full-document transaction calls, and explicit review for unresolved evidence. These gates establish the tested support scope, not universal extraction accuracy.

The first concrete milestone is a hand-authored recipe for the troublesome Type 2 structure plus the retained summary stage, demonstrated on unseen short and long statements of that format. Only after the executor works should the LLM be asked to generate its recipes.

## Local evidence used for this plan

- [Agami diagnosis](AGAMI_ONLY_DIAGNOSIS.md) identifies duplicate reference roles, contaminated headers, failed activity, malformed currency candidates, and printed arithmetic conflicts.
- [Cost and native parser research](BANK_EXTRACTION_RND_20261001.md) records local timings and the native review-routing gap.
- [Current PDF routing](../accounting/bank_extraction.py) has local acceptance, optional layout guidance, and whole-document AI fallback; its summary stage currently belongs to the latter route.
- [Current compact guidance](../accounting/statement_guidance.py) and [source hints](../accounting/statement_hints.py) provide reusable provider-budget and evidence-binding primitives, but are not a persistent recipe registry.
- [Summary schema](../structured_outputs/structured_output.py), [local contract](../accounting/local_contract.py), and [shared financial validation](../AI/statement_math_validator.py) define the existing boundaries to extend.
