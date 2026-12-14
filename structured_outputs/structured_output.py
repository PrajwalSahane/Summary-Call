from typing import Annotated, Literal
from decimal import Decimal

from pydantic import BaseModel, Field, WithJsonSchema, field_validator

from date_norm import normalize_to_dd_mm_yyyy

# Keep the provider's numeric JSON schema while validating response.text exactly.
Money = Annotated[Decimal, WithJsonSchema({'type': 'number'})]


class Transaction(BaseModel):
    page_number: int | None = Field(
        None,
        description="PDF page number (1-indexed) this transaction was extracted from.",
    )
    date: str = Field(
        ...,
        description="Transaction date as DD/MM/YYYY (slashes, zero-padded).",
    )

    @field_validator("date", mode="before")
    @classmethod
    def _normalize_date(cls, v):
        if v is None:
            raise ValueError("date is required")
        s = str(v).strip()
        if not s:
            raise ValueError("date is required")
        n = normalize_to_dd_mm_yyyy(s)
        return n if n else s
    description: str = Field(
        ...,
        description="Full transaction narration / particulars as printed.",
    )
    amount: Money = Field(
        ...,
        ge=0, max_digits=18, decimal_places=2,
        description="Absolute transaction amount (always positive).",
    )
    direction: Literal["Withdrawal", "Deposit"] = Field(
        ...,
        description=(
            "Money direction for THIS account, taken strictly from the DR/CR column: "
            "'Withdrawal' (money out / Debit / DR) or 'Deposit' (money in / Credit / CR)."
        ),
    )
    voucher_type: Literal["Payment", "Receipt", "Contra", "Journal", "Sales", "Purchase"] = Field(
        ...,
        description=(
            "Tally voucher classification from narration meaning. Default: Withdrawal→Payment, "
            "Deposit→Receipt. Use Contra only for cash↔bank or explicit self/own-account transfers "
            "(ATM, cash dep/wdl, SELF/OWN A/C in narration). UPI/NEFT to a named third party "
            "(different person, even shared surname) is always Receipt/Payment — never Contra. "
            "Use Journal/Sales/Purchase only when narration clearly indicates it."
        ),
    )
    balance: Money | None = Field(
        None,
        max_digits=18, decimal_places=2,
        description="Running account balance after this transaction, if printed.",
    )


class BankStatement(BaseModel):
    account_number: str | None = Field(
        None, description="Bank account number as printed on the statement."
    )
    account_holder: str | None = Field(
        None, description="Name of the account holder."
    )
    bank_name: str | None = Field(None, description="Name of the bank.")
    transactions: list[Transaction] = Field(
        default_factory=list,
        description="Ordered list of all transactions found on this page.",
    )

class BalanceSummary(BaseModel):
    statement_start_date: str | None = Field(
        None,
        description="Statement period start date only, as DD/MM/YYYY (slashes, zero-padded).",
    )
    statement_end_date: str | None = Field(
        None,
        description="Statement period end date only, as DD/MM/YYYY (slashes, zero-padded).",
    )

    @field_validator("statement_start_date", "statement_end_date", mode="before")
    @classmethod
    def _normalize_summary_dates(cls, v):
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            return None
        n = normalize_to_dd_mm_yyyy(s)
        return n if n else s
    opening_balance: Money | None = Field(
        None, description="Opening balance at the start of the statement period."
    )
    closing_balance: Money | None = Field(
        None, description="Closing balance at the end of the statement period."
    )
    total_debits: Money | None = Field(
        None, description="Total debits/withdrawals for the statement period."
    )
    total_credits: Money | None = Field(
        None, description="Total credits/deposits for the statement period."
    )
    transaction_count: int | None = Field(
        None, description="Number of transactions shown in statement summary, if printed."
    )
    notes: str | None = Field(
        None, description="Optional short note about any ambiguity."
    )
