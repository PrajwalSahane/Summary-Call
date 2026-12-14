"""Explicit read-only snapshot import. Never initializes or migrates accounting tables."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os

import asyncpg

from dashboard.models import Call, Recipe, Run


def object_value(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def classify(extraction):
    pages = extraction.get("pages")
    count = extraction.get("page_count")
    if not isinstance(pages, list) or not count or len(pages) != count:
        return "unknown", None
    modes = [p.get("method") if isinstance(p, dict) else None for p in pages]
    if not all(m in ("text", "ocr") for m in modes) or {
        p.get("page") for p in pages
    } != set(range(1, count + 1)):
        return "unknown", None
    scanned = modes.count("ocr")
    return (
        "digital" if scanned == 0 else "scanned" if scanned == count else "mixed"
    ), scanned


def statement_run(row):
    report = object_value(row["validation_report_json"])
    extraction = object_value(report.get("extraction"))
    info = object_value(extraction.get("recipe") or extraction.get("config_attempt"))
    kind, scanned = classify(extraction)
    stages = info.get("stages") or []
    calls = []
    for index, stage in enumerate(stages):
        tokens = object_value(stage.get("tokens"))
        cached = stage.get("cached") is True
        cost = stage.get("cost_usd")
        calls.append(
            Call(
                id=f"statement-{row['id']}-stage-{index}",
                stage=stage.get("phase", "unrecorded"),
                provider=stage.get("provider") or "unrecorded",
                requested_model=stage.get("model") or "unrecorded",
                evidence="stage_aggregate",
                requests=0 if cached else stage.get("requests"),
                status="cached"
                if cached
                else "complete"
                if stage.get("status") == "complete"
                else "unknown",
                input_tokens=0 if cached else tokens.get("prompt"),
                output_tokens=0 if cached else tokens.get("output"),
                thinking_tokens=0 if cached else tokens.get("thinking"),
                cost_usd=Decimal(0)
                if cached
                else Decimal(str(cost))
                if cost is not None
                else None,
                cost_basis="not_applicable"
                if cached
                else "reported"
                if cost is not None
                else "unknown",
                duration_seconds=stage.get("elapsed_seconds"),
            )
        )
    # Whole-document fallback can contain prior stage usage. Use its stored total once,
    # rather than adding a total to the same partially attributed stages a second time.
    if not stages or extraction.get("config_attempt"):
        calls = [
            Call(
                id=f"statement-{row['id']}-legacy",
                stage="document_total",
                evidence="legacy_aggregate",
                requests=None,
                input_tokens=row["genai_prompt_tokens"],
                output_tokens=row["genai_output_tokens"],
                thinking_tokens=row["genai_thinking_tokens"],
            )
        ]
    if stages and not extraction.get("config_attempt"):
        remainder = {field: max(0,(row.get(column) or 0)-sum(getattr(call,field) or 0 for call in calls))
            for field,column in (("input_tokens","genai_prompt_tokens"),("output_tokens","genai_output_tokens"),("thinking_tokens","genai_thinking_tokens"))}
        if any(remainder.values()):
            calls.append(Call(id=f"statement-{row['id']}-unattributed",stage="unattributed_retries",evidence="legacy_aggregate",requests=None,**remainder))
    review = object_value(report.get("review"))
    status = (
        "processing"
        if row["status"] == "processing"
        else "failed"
        if row["status"] == "failed"
        else "review"
        if report.get("status") == "FAILED"
        or review.get("posting_blockers")
        or review.get("permission_to_post") is False
        or extraction.get("review_required")
        or info.get("blockers")
        else "complete"
    )
    cache = info.get("cache_state")
    recipe_id = info.get("recipe_id")
    route = (
        "learned"
        if cache in ("hit", "hit_after_wait")
        else "new_format"
        if cache == "saved"
        else "local"
        if extraction.get("method") == "local"
        else "unknown"
    )
    return Run(
        id=f"accounting-statement-{row['id']}",
        source_id=review.get("source_sha256")
        or info.get("source_sha256")
        or f"accounting-source-{row['id']}",
        firm_id=str(row["firm_id"]),
        customer=row["customer"],
        company_id=str(row["company_id"]),
        company=row["company"],
        filename=row["file_name"] or f"Statement {row['id']}",
        started_at=row["created_at"],
        input_type=kind,
        classification_basis="complete_page_method_report"
        if kind != "unknown"
        else "not_recorded",
        pages=extraction.get("page_count"),
        scanned_pages=scanned,
        route=route,
        status=status,
        ocr_pages=extraction.get("ocr_page_count")
        if extraction.get("method") == "local"
        else None,
        rows_extracted=row["total"],
        recipe=Recipe(
            id=recipe_id,
            engine=info.get("engine") or "unrecorded",
            status=info.get("recipe_status") or "unrecorded",
            origin="reused" if route == "learned" else "unrecorded",
        )
        if recipe_id
        else None,
        model=next(
            (c.requested_model for c in calls if c.requested_model != "unrecorded"),
            None,
        ),
        strategy="config_first" if info.get("engine") == "pdfplumber-1" else None,
        persistence="saved",
        calls=calls,
        telemetry_complete=False,
        reasons=[str(v)[:150] for v in info.get("blockers", [])][:30],
        provenance="accounting_import",
    )


async def import_accounting(store, *, days=90, scopes=None):
    dsn = os.environ.get("DASHBOARD_SOURCE_DATABASE_URL")
    if not dsn:
        raise ValueError(
            "Set DASHBOARD_SOURCE_DATABASE_URL explicitly to a read-only accounting database connection."
        )
    if store.metadata("mode") == "demo":
        raise ValueError("Cannot import real data into the demo database")
    conn = await asyncpg.connect(
        dsn, command_timeout=30, server_settings={"default_transaction_read_only": "on"}
    )
    try:
        async with conn.transaction(readonly=True):
            rows = await conn.fetch(
                """
                SELECT s.id,s.company_id,s.file_name,s.created_at,s.status,s.total,
                       s.validation_report_json,s.ocr_page_count,s.genai_prompt_tokens,
                       s.genai_output_tokens,s.genai_thinking_tokens,c.firm_id,c.name AS company,f.name AS customer
                FROM statements s JOIN companies c ON c.id=s.company_id JOIN firms f ON f.id=c.firm_id
                WHERE s.created_at >= $1 AND ($2::integer[] IS NULL OR c.firm_id=ANY($2))
                ORDER BY s.created_at DESC,s.id DESC LIMIT 10001
            """,
                datetime.now(timezone.utc) - timedelta(days=days),
                [int(s) for s in scopes] if scopes is not None else None,
            )
        if len(rows) > 10000:
            raise ValueError(
                "Import exceeds 10,000 statements. Narrow --days or firm scope."
            )
        runs = [statement_run(dict(row)) for row in rows]
        changed = sum(store.save(run, imported=True) for run in runs)
        stamp = {
            "at": datetime.now(timezone.utc).isoformat(),
            "records": len(rows),
            "changed": changed,
            "source": "Read-only accounting statement snapshot",
            "limitations": "Failed jobs without saved statements and unrecorded timing/resource/model data are not reconstructable.",
        }
        store.metadata("mode", "live")
        store.metadata("last_import", stamp)
        return stamp
    finally:
        await conn.close()
