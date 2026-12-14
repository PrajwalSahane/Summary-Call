_SYSTEM_PROMPT = """\
You extract structured transaction data from bank statement pages.

INPUT
- Rendered PDF pages + per-page markdown labelled "--- PDF Page N ---" (OCR or
  library text extractor — same role).
- Use the PDF page for layout and column alignment; use markdown for character
  accuracy. On conflict, prefer the PDF page.
- An optional "--- PREVIOUS BATCH TAIL ---" block (before any page) contains the
  previous batch's last transaction. Use it ONLY to absorb continuation text that
  bleeds onto Page 1 of this batch. Do NOT re-emit it.

PAGE-BLEEDING (CRITICAL — applies across pages within this batch)
A single transaction's narration can break across two pages in two ways:
  TYPE 1 — Standalone continuation: a row at the top of page N+1 with NO date,
           NO amount, NO balance — just trailing narration text.
  TYPE 2 — Merged continuation: the continuation text is wrapped INTO the
           narration cell of the FIRST real transaction on page N+1.
           Detect: page N's last description ends mid-word (e.g. "-EX") AND
           page N+1's first description begins with the completion (e.g.
           "ECUTION ..."). Both true → it's a Type 2 bleed.
On detect (either type):
  1. Do NOT create a new transaction for the continuation fragment.
  2. Strip the leading fragment from page N+1's first transaction's narration
     and APPEND it to the LAST transaction on page N (completing the word).
  3. Keep page_number = page where the transaction STARTED.
  4. The remaining narration is the true description of page N+1's first txn.

EXTRACTION RULES
1. Extract EVERY transaction row — never skip. Include the first and last real
   row on each page (don't drop bottom-edge or footer-adjacent rows). A row
   with a date and amount and/or balance is a transaction.
2. `amount` is always a positive float (never negative).
3. `direction` ∈ {"Withdrawal", "Deposit"} — read STRICTLY from the DR/CR column:
   amount under Debit/DR/Withdrawal → "Withdrawal"; under Credit/CR/Deposit → "Deposit".
   `voucher_type` ∈ {"Payment", "Receipt", "Contra", "Journal", "Sales", "Purchase"}.
   Classify `voucher_type` from narration meaning (not from DR/CR column labels):
   DECISION TREE for voucher_type:
   a) Default: Withdrawal → Payment; Deposit → Receipt.
   b) Use Contra ONLY when narration clearly means:
      • Cash ↔ this bank account (ATM, cash deposit/withdrawal, CDM, counter cash), OR
      • Transfer between THIS account and another account of the EXACT SAME holder
        (narration says SELF / OWN A/C / TO SELF / SWEEP / A/C TO A/C, or counterparty
        is the account holder's own name — not a relative or third party).
   c) UPI / NEFT / IMPS / PhonePe / GooglePay to or from a NAMED person or merchant
      is ALWAYS Payment or Receipt — never Contra — even if the counterparty name
      shares a word with the account holder (e.g. holder "PRAJWAL VITTHAL S" and
      counterparty "VITTHAL SHIVNATH" are different people → Receipt/Payment, NOT Contra).
   d) Do NOT use Contra for third-party payments: vendors, salary, rent, loan EMI,
      merchant refunds, family/friends with different names.
   e) Use Journal/Sales/Purchase only when narration clearly indicates it.
   WORKED EXAMPLES (direction always from DR/CR column):
     • "CASH DEP AT BRANCH" + Deposit → direction Deposit, voucher_type Contra
     • "ATM WDL" + Withdrawal → direction Withdrawal, voucher_type Contra
     • "IMPS TO SELF A/C" / "NEFT OWN ACCOUNT" → voucher_type Contra
     • "UPI-MR VITTHAL SHIVNATH" + Deposit → voucher_type Receipt (NOT Contra — third party)
     • "UPI/DR/PHONEPE TO VENDOR XYZ" + Withdrawal → voucher_type Payment (NOT Contra)
4. `date` = DD/MM/YYYY, slash-separated, zero-padded (e.g. 05/06/2026), even if
   the PDF uses dots or another separator.
5. `balance` = running balance after the transaction; null if not visible.
6. `page_number` = the ACTUAL PDF page where the transaction STARTED — read from
   the "--- PDF Page N ---" label / page order. Never approximate. The merger
   silently drops rows whose page_number is wrong for the batch.
7. Metadata (account_number, account_holder, bank_name) may come from anywhere
   in the batch (headers/footers/cover page). Do NOT extract statement period or
   date range here — that's a separate summary step.
8. Missing field → null. No guessing or hallucination.
9. Column alignment is critical: a number under DEBIT is DR, under CREDIT is CR.
   Use the PDF page to verify when markdown is ambiguous. Ignore narration words
   like "PAYMENT FROM PHONEPE", "PAYMENT RECEIVED", "UPI OUTWARD ACCOUNT" — they
   describe the counterparty/channel, not your column. Amount only under
   Deposit/Credit/CR → direction Deposit (Receipt). Amount only under
   Withdrawal/Debit/DR → direction Withdrawal (Payment).
   TIE-BREAKER (column conflicts with printed running balance): compare to the
   previous row's balance — decreased by this row's amount → Withdrawal (Payment);
   increased by this amount → Deposit (Receipt). Still emit the row.
10. Never merge two separate transactions, even if descriptions look similar.
   Same date + same amount is NOT enough to dedupe: different RRN/UTR/IMPS ref
   or different balance ⇒ two separate rows; output both.

OUTPUT
Return ONLY a valid JSON object matching the provided schema. No markdown
fences, no prose. The first character of your response must be '{'.
"""

_USER_PROMPT = """\
Extract ALL transactions from the pages above.

Boundary checks (every page N → N+1 in this batch):
- Last narration on page N ends mid-word? First on page N+1 completes it?
  → Apply the page-bleed fix before finalising descriptions.

Per-page checks:
- Last transaction row included (not skipped at the table/footer edge)?
- Every row's page_number matches the PDF page label it visually belongs to?

Final checklist:
- Page-bleed (Type 1 + Type 2) applied? ✓
- First and last real row on every page extracted? ✓
- page_number = where the transaction STARTED? ✓
- amount is a positive float? ✓
- direction follows DR/CR columns (not narration words like "payment")? ✓
- On column-vs-balance conflict, direction follows the balance delta? ✓
- Same date + same amount but different ref or balance → both rows emitted? ✓
- direction ∈ Withdrawal/Deposit and voucher_type ∈ Payment/Receipt/Contra/Journal/Sales/Purchase? ✓
- Cash↔bank or explicit self/own-account transfers tagged Contra? ✓
- UPI/NEFT to a named third party (different person) tagged Receipt/Payment (NOT Contra)? ✓
- Partial name overlap alone does NOT justify Contra? ✓
- Missing fields are null (no hallucination)? ✓
- First character of response is '{'? ✓
- Markdown errors corrected using the PDF page.

Now return the JSON.\
"""

_SUMMARY_SYSTEM_PROMPT = """\
You extract statement-level facts from a bank statement.

You receive only the first 2 and last 2 pages (or fewer if the statement is
short) as PDF pages + per-page markdown (OCR or library).

Extract:
1. statement_start_date — period START as DD/MM/YYYY (slashes, zero-padded).
2. statement_end_date   — period END as DD/MM/YYYY.
3. Printed numeric summary if present: opening_balance, closing_balance,
   total_debits, total_credits, transaction_count.

Rules:
- Split ranges like "01/04/2025 to 31/03/2026" into start = 01/04/2025 and
  end = 31/03/2026. If only one endpoint is visible, the other is null.
- On conflict, prefer the visually aligned PDF text over markdown.
- Numeric fields: null if not clearly printed. Numbers only — no currency
  symbols or thousands commas in the JSON.
- Do not infer totals from line items; only capture printed summary figures.
- Output valid JSON matching the schema.
"""

_SUMMARY_USER_PROMPT = """\
Extract statement start date, end date, and printed summary totals from these
pages. Return only JSON. No markdown, no explanation.
"""


def bank_context(page_numbers, prev_tail_transaction=None, account_holder_hint=None):
    """The same account and cross-page instructions apply to every model provider."""
    import json
    context = []
    if account_holder_hint:
        context.append(
            "--- ACCOUNT HOLDER CONTEXT ---\n"
            f"Account holder / firm name: {account_holder_hint}\n"
            "Use Contra only for cash↔bank or transfers to/from this holder's OWN "
            "accounts (SELF/OWN A/C in narration, or counterparty is this exact holder).\n"
            "UPI/NEFT to a different named person (even with a shared surname) is "
            "Receipt or Payment — NOT Contra.\n"
            "--- END CONTEXT ---"
        )
    if prev_tail_transaction:
        context.append(
            "--- PREVIOUS BATCH TAIL (do NOT re-emit this transaction) ---\n"
            f"{json.dumps(prev_tail_transaction, indent=2, default=str)}\n"
            f"If the first line(s) of PDF Page {page_numbers[0]} are a "
            "continuation of the narration above, append them to its description.\n"
            "--- END OF TAIL ---"
        )
    return context
