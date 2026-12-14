"""One definition for every card, cohort, chart and export."""

from collections import defaultdict
from decimal import Decimal

TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens")
SUCCESS = {"complete", "review"}


def quantile(values, q):
    if not values:
        return None
    values = sorted(values)
    pos = (len(values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (pos - lo), 4)


def money(value):
    return str(value.quantize(Decimal(".0000000001")))


def run_totals(run):
    calls = [c for c in run.calls if c.status != "cached"]
    result = {}
    for field in (*TOKEN_FIELDS, "cost_usd"):
        values = [getattr(c, field) for c in calls]
        result[field] = sum(
            (v for v in values if v is not None),
            Decimal(0) if field == "cost_usd" else 0,
        )
        result[field + "_complete"] = run.telemetry_complete and all(
            v is not None for v in values
        )
    result["requests"] = sum(c.requests or 0 for c in calls)
    result["requests_complete"] = run.telemetry_complete and all(
        c.requests is not None for c in calls
    )
    result["cached_stages"] = sum(c.status == "cached" for c in run.calls)
    return result


def summarize(runs):
    totals = [run_totals(r) for r in runs]
    calls = [c for r in runs for c in r.calls if c.status != "cached"]
    measured_cost = [t["cost_usd"] for t in totals if t["cost_usd_complete"]]
    tokens = {
        field: {
            "known": sum(t[field] for t in totals),
            "complete_runs": sum(t[field + "_complete"] for t in totals),
        }
        for field in TOKEN_FIELDS
    }
    documents = {}
    for run in sorted(runs, key=lambda r: (r.started_at, r.id)):
        documents[(run.firm_id, run.company_id, run.source_id)] = run.input_type
    return {
        "runs": len(runs),
        "documents": len(documents),
        "pages": sum(r.pages or 0 for r in runs),
        "pages_known_runs": sum(r.pages is not None for r in runs),
        "tokens": tokens,
        "total_known_tokens": sum(v["known"] for v in tokens.values()),
        "known_cost_usd": money(sum((t["cost_usd"] for t in totals), Decimal(0))),
        "reported_cost_usd": money(
            sum(
                (
                    c.cost_usd
                    for c in calls
                    if c.cost_usd is not None and c.cost_basis == "reported"
                ),
                Decimal(0),
            )
        ),
        "estimated_cost_usd": money(
            sum(
                (
                    c.cost_usd
                    for c in calls
                    if c.cost_usd is not None and c.cost_basis == "estimated"
                ),
                Decimal(0),
            )
        ),
        "cost_complete_runs": len(measured_cost),
        "unknown_cost_records": sum(c.cost_usd is None for c in calls),
        "requests": sum(t["requests"] for t in totals),
        "requests_complete_runs": sum(t["requests_complete"] for t in totals),
        "telemetry_complete_runs": sum(r.telemetry_complete for r in runs),
        "cached_stages": sum(t["cached_stages"] for t in totals),
        "routes": {
            route: sum(r.route == route for r in runs)
            for route in (
                "learned",
                "new_format",
                "full_ai",
                "local",
                "blocked",
                "unknown",
            )
        },
        "persistence": {
            state: sum(r.persistence == state for r in runs)
            for state in ("saved", "failed", "pending", "unrecorded")
        },
        "status": {
            s: sum(r.status == s for r in runs)
            for s in (
                "complete",
                "review",
                "failed",
                "blocked",
                "processing",
                "cancelled",
            )
        },
        "input_types": {
            kind: {
                "runs": sum(r.input_type == kind for r in runs),
                "documents": sum(value == kind for value in documents.values()),
            }
            for kind in ("digital", "scanned", "mixed", "unknown")
        },
        "p50_seconds": quantile(
            [r.duration_seconds for r in runs if r.duration_seconds is not None], 0.5
        ),
        "p95_seconds": quantile(
            [r.duration_seconds for r in runs if r.duration_seconds is not None], 0.95
        ),
    }


def resources(runs):
    """Successful processing cohorts; each average exposes its measured denominator."""
    results = []
    for kind in ("digital", "scanned", "mixed", "unknown"):
        all_rows = [r for r in runs if r.input_type == kind]
        rows = [r for r in all_rows if r.status in SUCCESS]
        averages = {}
        for field in (
            *TOKEN_FIELDS,
            "cost_usd",
            "requests",
            "duration_seconds",
            "cpu_seconds",
            "peak_memory_mb",
            "ocr_pages",
            "source_bytes",
        ):
            samples = []
            page_numerator, page_denominator = Decimal(0), 0
            for run in rows:
                if field in (*TOKEN_FIELDS, "cost_usd", "requests"):
                    totals = run_totals(run)
                    value = totals[field] if totals[field + "_complete"] else None
                else:
                    value = getattr(run, field)
                if value is not None:
                    samples.append(value)
                    if run.pages and field != "peak_memory_mb":
                        page_numerator += Decimal(str(value))
                        page_denominator += run.pages
            avg = (
                sum((Decimal(str(v)) for v in samples), Decimal(0)) / len(samples)
                if samples
                else None
            )
            averages[field] = {
                "average": str(avg)
                if field == "cost_usd" and avg is not None
                else float(avg)
                if avg is not None
                else None,
                "samples": len(samples),
                "eligible": len(rows),
                "per_page": str(page_numerator / page_denominator)
                if field == "cost_usd" and page_denominator
                else float(page_numerator / page_denominator)
                if page_denominator
                else None,
                "measured_pages": page_denominator,
            }
        results.append(
            {
                "input_type": kind,
                "runs": len(all_rows),
                "processed_runs": len(rows),
                "blocked_runs": sum(r.status == "blocked" for r in all_rows),
                "averages": averages,
                "p95_seconds": quantile(
                    [
                        r.duration_seconds
                        for r in rows
                        if r.duration_seconds is not None
                    ],
                    0.95,
                ),
            }
        )
    return results


def model_usage(runs):
    groups = defaultdict(list)
    for run in runs:
        for call in run.calls:
            if call.status != "cached":
                groups[(call.provider, call.requested_model)].append((run, call))
    return [
        {
            "provider": provider,
            "model": model,
            "records": len(items),
            "requests": sum(c.requests or 0 for _, c in items),
            "input_tokens": sum(c.input_tokens or 0 for _, c in items),
            "output_tokens": sum(c.output_tokens or 0 for _, c in items),
            "thinking_tokens": sum(c.thinking_tokens or 0 for _, c in items),
            "known_cost_usd": money(
                sum((c.cost_usd or Decimal(0) for _, c in items), Decimal(0))
            ),
            "unknown_cost_records": sum(c.cost_usd is None for _, c in items),
            "unknown_token_records": sum(
                any(getattr(c, f) is None for f in TOKEN_FIELDS) for _, c in items
            ),
            "failed_records": sum(c.status in ("failed", "unknown") for _, c in items),
            "p95_seconds": quantile(
                [
                    c.duration_seconds
                    for _, c in items
                    if c.duration_seconds is not None
                ],
                0.95,
            ),
        }
        for (provider, model), items in sorted(groups.items())
    ]


def payload(runs):
    return {
        "summary": summarize(runs),
        "resources": resources(runs),
        "daily": daily(runs),
        "models": model_usage(runs),
        "customers": [
            {"id": firm, "name": rows[0].customer, **summarize(rows)}
            for firm, rows in firm_groups(runs).items()
        ],
        "stages": stage_usage(runs),
    }


def firm_groups(runs):
    groups = defaultdict(list)
    for run in runs:
        groups[run.firm_id].append(run)
    return groups


def daily(runs):
    groups = defaultdict(list)
    for run in runs:
        groups[run.started_at.date().isoformat()].append(run)
    return [{"date": date, **summarize(rows)} for date, rows in sorted(groups.items())]


def stage_usage(runs):
    groups = defaultdict(list)
    for run in runs:
        for call in run.calls:
            groups[call.stage].append(call)
    return [
        {
            "stage": stage,
            "requests": sum(c.requests or 0 for c in calls),
            "known_tokens": sum(
                sum(getattr(c, f) or 0 for f in TOKEN_FIELDS) for c in calls
            ),
            "known_cost_usd": money(
                sum((c.cost_usd or Decimal(0) for c in calls), Decimal(0))
            ),
        }
        for stage, calls in sorted(groups.items())
    ]


def filter_runs(runs, *, input_type=None, status=None, search=None, model=None):
    if input_type:
        runs = [r for r in runs if r.input_type == input_type]
    if status:
        runs = [r for r in runs if r.status == status]
    if search:
        term = search.casefold()
        runs = [
            r
            for r in runs
            if term in f"{r.id} {r.filename} {r.customer} {r.company}".casefold()
        ]
    if model:
        runs = [r for r in runs if any(c.requested_model == model for c in r.calls)]
    return runs
