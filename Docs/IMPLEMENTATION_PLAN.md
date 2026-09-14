# Accounting product implementation plan

Current release sequencing and page acceptance criteria:
[QUALITY_RELEASE_PLAN.md](QUALITY_RELEASE_PLAN.md), updated 8 September 2026.

Scope: complete the gaps identified in the September 7, 2026 competitive audit, preserving the existing bank review and Tally workflows.

## 1. Correctness and foundations
- Parse bank CSV/XLSX/XLS files; detect headers, normalize dates and amounts, reject ambiguous rows, preserve source references, validate balances.
- Use isolated upload names and size limits; enforce company ownership for every import.
- Correct purchase accounting: party, purchase/sales, tax and inventory allocations; reject invalid totals and dates.
- Prevent repeated and concurrent posting; persist ambiguous outcomes so timeouts are never treated as safe failures.
- Tests: malformed input, multi-sheet imports, money precision, voucher balance/signs, tenant isolation, retry outcomes.

## 2. Document workspace
- Purchase, sales, credit-note and debit-note import/review with editable invoice and item details.
- Excel/CSV templates and GSTR-1/2A/2B JSON ingestion.
- PDF/image invoice extraction through the configured AI provider; human verification before posting.
- Durable documents, validation issues, audit events, duplicate identification, export and per-document posting results.
- Preserve the existing purchase history while moving new work to the document workspace.

## 3. Reconciliation
- Compare books and GST documents by GSTIN, invoice, date and amount; separate exact matches, mismatches, missing documents and ambiguous duplicates.
- Explicit period and company scope; export reconciliation workpapers and summaries.
- No inference that a matching invoice establishes legal ITC eligibility.
- Bank-to-books matching using statement transactions and imported Tally vouchers.

## 4. Tally workspace
- Extend master creation/editing to stock items and existing ledgers.
- Stable document identifiers, verified company binding and deterministic voucher generation.
- Validate actual Tally acceptance before marking documents posted.
- Live Windows/Tally acceptance is a release gate, separate from generated XML tests.

## 5. External integrations and release
- GST/IMS filing requires a selected provider, authorized taxpayer access, provider schema validation and sandbox acceptance. Never show local draft/export success as government filing success.
- Direct Vyapar access requires supported API/export documentation and authorized access; file-based imports can work independently.
- WhatsApp collection requires configured business messaging access and client consent; do not fabricate delivery.
- Document supported formats, deployment/migrations, configuration and remaining release gates.

## Acceptance and rollout
Every feature must have a usable UI, an authorized backend path, persisted state where required, explicit failure handling and meaningful tests. Deliver additive migrations. Do not run development migrations against a configured production database. Build the frontend and test pure accounting/import logic plus API boundaries with isolated fixtures. Pilot with representative anonymized documents before production release.

## Progress
- Core import, document, reconciliation, master-management and posting implementations completed and tested.
- Full status and operational details: [DELIVERY_STATUS.md](DELIVERY_STATUS.md).
- GST/IMS filing, direct Vyapar synchronization and WhatsApp remain pending provider access and implementation; they are not marked complete.
- Live Tally/OCR acceptance and commercial rollout checks remain release gates.
