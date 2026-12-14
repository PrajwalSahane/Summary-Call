"""Deterministic synthetic activity. Never mixed into an imported database."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import random

from dashboard.models import Call, Recipe, Run


def demo_runs():
    randomizer = random.Random(42)
    now = datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0)
    companies = [
        ("Atlas & Co", "Atlas Textiles"),
        ("Meridian Advisors", "Meridian Foods"),
        ("Northstar CA", "Northstar Trading"),
        ("Sage Partners", "Sage Retail"),
    ]
    result = []
    for index in range(112):
        firm = index % 4
        customer, company = companies[firm]
        kind = ["digital"] * 6 + ["scanned"] * 3 + ["mixed"]
        kind = kind[index % 10]
        pages = randomizer.randint(4, 46)
        route = (
            "full_ai"
            if kind != "digital"
            else "new_format"
            if index % 3 == 0
            else "learned"
        )
        status = (
            "blocked"
            if index % 23 == 0
            else "failed"
            if index % 19 == 0
            else "review"
            if index % 7 == 0
            else "complete"
        )
        calls = []
        stages = (
            []
            if status == "blocked"
            else (
                ["ocr", "extraction", "summary"]
                if kind != "digital"
                else ["summary", "learning"]
                if route == "new_format"
                else ["summary"]
            )
        )
        for attempt, stage in enumerate(stages):
            thinking = randomizer.randint(120, 1400) if stage == "extraction" else 0
            input_tokens = (
                pages * randomizer.randint(200, 850)
                if stage == "extraction"
                else randomizer.randint(1100, 7000)
            )
            output_tokens = (
                pages * randomizer.randint(40, 180)
                if stage == "extraction"
                else randomizer.randint(180, 650)
            )
            unknown = status == "failed" and attempt == len(stages) - 1
            cost = (
                Decimal(pages) * Decimal(".002")
                if stage == "ocr"
                else Decimal(input_tokens) * Decimal(".0000003")
                + Decimal(output_tokens + thinking) * Decimal(".0000008")
            )
            calls.append(
                Call(
                    id=f"demo-{index}-{attempt}",
                    stage=stage,
                    provider="mistral" if stage == "ocr" else "openrouter",
                    requested_model="mistral-ocr-latest"
                    if stage == "ocr"
                    else "google/gemma-4-31b-it",
                    returned_model=None
                    if unknown
                    else "mistral-ocr-latest"
                    if stage == "ocr"
                    else "google/gemma-4-31b-it",
                    status="unknown" if unknown else "complete",
                    input_tokens=None
                    if unknown
                    else 0
                    if stage == "ocr"
                    else input_tokens,
                    output_tokens=None
                    if unknown
                    else 0
                    if stage == "ocr"
                    else output_tokens,
                    thinking_tokens=None if unknown else thinking,
                    cached_input_tokens=None
                    if unknown
                    else input_tokens // 5
                    if stage == "summary"
                    else 0,
                    cost_usd=None if unknown else cost,
                    cost_basis="unknown" if unknown else "reported",
                    ocr_pages=pages if stage == "ocr" else 0,
                    duration_seconds=90
                    if unknown
                    else round(
                        pages * 0.6 if stage == "ocr" else randomizer.uniform(2, 12), 2
                    ),
                    error_code="request_timeout" if unknown else None,
                )
            )
        duration = (
            1.2
            if status == "blocked"
            else round(sum(c.duration_seconds for c in calls) + pages * 0.3, 2)
        )
        resource_known = index % 5 != 0
        result.append(
            Run(
                id=f"demo-{index:04}",
                source_id=f"source-{index}",
                firm_id=str(firm + 1),
                customer=customer,
                company_id=str((firm + 1) * 10),
                company=company,
                filename=f"{company.lower().replace(' ', '-')}-{index + 1:03}.pdf",
                started_at=now - timedelta(days=27 - index // 4, minutes=index * 3),
                input_type=kind,
                classification_basis="synthetic_page_classification",
                pages=pages,
                scanned_pages=0
                if kind == "digital"
                else pages
                if kind == "scanned"
                else pages // 2,
                source_bytes=pages * randomizer.randint(25000, 240000),
                route="blocked" if status == "blocked" else route,
                status=status,
                duration_seconds=duration,
                cpu_seconds=round(pages * (0.9 if kind != "digital" else 0.12), 2)
                if resource_known
                else None,
                peak_memory_mb=randomizer.randint(200, 580)
                if kind != "digital" and resource_known
                else randomizer.randint(70, 150)
                if resource_known
                else None,
                resource_scope="isolated_worker" if resource_known else "unrecorded",
                ocr_pages=pages if "ocr" in stages else 0,
                rows_extracted=pages * 22 if status in ("complete", "review") else None,
                recipe=Recipe(
                    id=f"format-{firm}",
                    status="candidate" if route == "new_format" else "verified",
                    origin="learned" if route == "new_format" else "reused",
                    reviewed_sources=0 if route == "new_format" else 3,
                )
                if kind == "digital"
                else None,
                model="google/gemma-4-31b-it",
                strategy="config_first",
                full_ai_enabled=status != "blocked",
                persistence="saved"
                if status in ("complete", "review")
                else "unrecorded",
                reasons=["full_ai_extraction_disabled"]
                if status == "blocked"
                else ["provider_outcome_unknown"]
                if status == "failed"
                else ["source_review_required"]
                if status == "review"
                else [],
                calls=calls,
                telemetry_complete=True,
                provenance="demo",
            )
        )
    return result
