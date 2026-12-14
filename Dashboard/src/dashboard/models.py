"""Small, provider-neutral telemetry contract. No document contents or credentials."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Call(Record):
    id: str = Field(min_length=1, max_length=150)
    stage: str = Field(default="extraction", max_length=100)
    provider: str = Field(default="unrecorded", max_length=100)
    requested_model: str = Field(default="unrecorded", max_length=150)
    returned_model: str | None = Field(default=None, max_length=150)
    status: Literal["complete", "failed", "unknown", "cached"] = "complete"
    evidence: Literal["attempt", "stage_aggregate", "legacy_aggregate"] = "attempt"
    requests: int | None = Field(default=1, ge=0, le=10000)
    input_tokens: int | None = Field(default=None, ge=0, le=10**12)
    output_tokens: int | None = Field(default=None, ge=0, le=10**12)
    thinking_tokens: int | None = Field(default=None, ge=0, le=10**12)
    cached_input_tokens: int | None = Field(default=None, ge=0, le=10**12)
    cost_usd: Decimal | None = Field(
        default=None, ge=0, max_digits=20, decimal_places=10
    )
    cost_basis: Literal["reported", "estimated", "unknown", "not_applicable"] = (
        "unknown"
    )
    duration_seconds: float | None = Field(
        default=None, ge=0, le=86400, allow_inf_nan=False
    )
    ocr_pages: int | None = Field(default=None, ge=0, le=100000)
    request_id: str | None = Field(default=None, max_length=150)
    error_code: str | None = Field(default=None, max_length=100)
    original_call_id: str | None = Field(default=None, max_length=150)

    @model_validator(mode="after")
    def consistency(self):
        if (
            self.cached_input_tokens is not None
            and self.input_tokens is not None
            and self.cached_input_tokens > self.input_tokens
        ):
            raise ValueError("cached input is a subset of input tokens")
        if self.cost_usd is not None and self.cost_basis == "unknown":
            raise ValueError("known cost requires its basis")
        if self.cost_basis == "not_applicable" and self.cost_usd not in (None, 0):
            raise ValueError("not applicable cost must be zero or unknown")
        if self.cost_usd is None and self.cost_basis in ("reported", "estimated"):
            raise ValueError("reported or estimated cost requires a value")
        if self.status == "cached":
            if self.requests != 0 or any(
                v not in (0, None)
                for v in (
                    self.input_tokens,
                    self.output_tokens,
                    self.thinking_tokens,
                    self.cost_usd,
                )
            ):
                raise ValueError(
                    "application cache reuse cannot consume new calls, tokens or cost"
                )
        return self


class Recipe(Record):
    id: str = Field(max_length=150)
    engine: str = Field(default="pdfplumber-1", max_length=100)
    status: Literal["candidate", "verified", "disabled", "unrecorded"] = "unrecorded"
    origin: Literal["learned", "defaults", "reused", "unrecorded"] = "unrecorded"
    reviewed_sources: int | None = Field(default=None, ge=0)


class Run(Record):
    id: str = Field(min_length=1, max_length=150)
    revision: int = Field(default=1, ge=1)
    source_id: str = Field(min_length=1, max_length=150)
    firm_id: str = Field(min_length=1, max_length=80)
    customer: str = Field(min_length=1, max_length=150)
    company_id: str = Field(min_length=1, max_length=80)
    company: str = Field(min_length=1, max_length=150)
    filename: str = Field(min_length=1, max_length=250)
    started_at: datetime
    input_type: Literal["digital", "scanned", "mixed", "unknown"] = "unknown"
    classification_basis: str = Field(default="not_recorded", max_length=150)
    pages: int | None = Field(default=None, ge=0, le=100000)
    scanned_pages: int | None = Field(default=None, ge=0, le=100000)
    source_bytes: int | None = Field(default=None, ge=0, le=10**12)
    route: Literal[
        "learned", "new_format", "full_ai", "local", "blocked", "unknown"
    ] = "unknown"
    status: Literal[
        "processing", "complete", "review", "failed", "blocked", "cancelled"
    ] = "processing"
    duration_seconds: float | None = Field(
        default=None, ge=0, le=604800, allow_inf_nan=False
    )
    cpu_seconds: float | None = Field(
        default=None, ge=0, le=604800, allow_inf_nan=False
    )
    peak_memory_mb: float | None = Field(
        default=None, ge=0, le=10**7, allow_inf_nan=False
    )
    resource_scope: Literal["isolated_worker", "unrecorded"] = "unrecorded"
    ocr_pages: int | None = Field(default=None, ge=0, le=100000)
    rows_extracted: int | None = Field(default=None, ge=0, le=10**7)
    recipe: Recipe | None = None
    model: str | None = Field(default=None, max_length=150)
    strategy: str | None = Field(default=None, max_length=100)
    full_ai_enabled: bool | None = None
    persistence: Literal["saved", "failed", "pending", "unrecorded"] = "unrecorded"
    reasons: list[str] = Field(default_factory=list, max_length=30)
    calls: list[Call] = Field(default_factory=list, max_length=3000)
    telemetry_complete: bool = False
    provenance: Literal[
        "telemetry", "accounting_import", "accounting_database", "demo"
    ] = "telemetry"

    @field_validator("started_at")
    @classmethod
    def utc(cls, value):
        if value.tzinfo is None:
            raise ValueError("started_at needs a timezone")
        return value.astimezone(timezone.utc)

    @field_validator("reasons")
    @classmethod
    def bounded_reasons(cls, values):
        if any(len(v) > 150 for v in values):
            raise ValueError("reason code too long")
        return values

    @model_validator(mode="after")
    def consistency(self):
        if len({c.id for c in self.calls}) != len(self.calls):
            raise ValueError("call IDs must be unique within a run")
        if (
            self.scanned_pages is not None
            and self.pages is not None
            and self.scanned_pages > self.pages
        ):
            raise ValueError("scanned pages exceeds document pages")
        if self.resource_scope != "isolated_worker" and (
            self.cpu_seconds is not None or self.peak_memory_mb is not None
        ):
            raise ValueError("CPU and peak memory require isolated worker measurements")
        return self
