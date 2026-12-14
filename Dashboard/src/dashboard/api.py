"""Independent, internal-only analytics API. Demo is an explicit isolated mode."""

from datetime import date, datetime, timedelta, timezone
import csv
import hmac
import io
import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from dashboard.analytics import payload, run_totals
from dashboard.accounting_queries import AccountingQuery
from dashboard.accounting_source import (
    AccountingSourceError,
    read_directory,
)
from dashboard.demo import demo_runs
from dashboard.models import Run
from dashboard.store import Conflict, Store

ROOT = Path(__file__).resolve().parents[2]


def create_app(*, path=None, demo=False, read_key=None, write_key=None, scopes=None):
    local_no_auth = os.environ.get("DASHBOARD_LOCAL_NO_AUTH") == "1"
    read_key = read_key or os.environ.get("DASHBOARD_API_KEY")
    write_key = write_key or os.environ.get("DASHBOARD_INGEST_KEY")
    if not demo and not local_no_auth and (not read_key or len(read_key) < 32):
        raise ValueError(
            "Set DASHBOARD_API_KEY to at least 32 characters, or start with --demo."
        )
    if not demo and scopes is None:
        configured = os.environ.get("DASHBOARD_ALLOWED_FIRMS", "")
        if not configured:
            raise ValueError(
                "Set DASHBOARD_ALLOWED_FIRMS to comma-separated firm IDs, or explicitly * for platform access."
            )
        scopes = None if configured == "*" else set(configured.split(","))
    data_source = os.environ.get("DASHBOARD_DATA_SOURCE", "telemetry")
    if data_source not in ("accounting", "telemetry"):
        raise ValueError("DASHBOARD_DATA_SOURCE must be accounting or telemetry")
    accounting_db = not demo and data_source == "accounting"
    store = Store(
        path
        or os.environ.get(
            "DASHBOARD_DB",
            str(ROOT / "var" / ("demo.sqlite3" if demo else "dashboard.sqlite3")),
        )
    )
    mode = "demo" if demo else "live"
    if store.metadata("mode") not in (None, mode):
        raise ValueError("Demo and live telemetry must use different database files.")
    store.metadata("mode", mode)
    if demo:
        for run in demo_runs():
            store.save(run, imported=True)
    app = FastAPI(
        title="Accounting Ops API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    @app.exception_handler(AccountingSourceError)
    async def source_error(request,exc):
        return JSONResponse({'detail':str(exc)},status_code=503)

    app.state.store = store
    security = HTTPBearer(auto_error=False)

    def authorized(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(security),
    ):
        if demo:
            return
        if local_no_auth:
            if not request.client or request.client.host not in ("127.0.0.1", "::1"):
                raise HTTPException(403, "Local dashboard access requires loopback")
            return
        if not credentials or not hmac.compare_digest(
            credentials.credentials.encode(), read_key.encode()
        ):
            raise HTTPException(
                401,
                "Internal dashboard key required",
                headers={"WWW-Authenticate": "Bearer"},
            )

    async def selected(
        start: date | None = None,
        end: date | None = None,
        customer: str | None = Query(default=None, max_length=80),
        company: str | None = Query(default=None, max_length=80),
        input_type: str | None = Query(
            default=None, pattern="^(digital|scanned|mixed|unknown)$"
        ),
        status: str | None = Query(
            default=None,
            pattern="^(processing|complete|review|failed|blocked|cancelled)$",
        ),
        search: str | None = Query(default=None, max_length=150),
        model: str | None = Query(default=None, max_length=150),
        _=Depends(authorized),
    ):
        if start and end and start > end:
            raise HTTPException(422, "Start date must precede end date")
        filters = dict(
            start=start.isoformat() if start else None,
            end=(end + timedelta(days=1)).isoformat()
            if end and end != date.max
            else None,
            customer=customer,
            company=company,
            input_type=input_type,
            status=status,
            search=search,
            model=model,
        )
        try:
            if accounting_db:
                return AccountingQuery(scopes, **filters)
            return store.read(scopes, **filters)
        except AccountingSourceError as exc:
            raise HTTPException(503, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(413, str(exc)) from None

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "mode": mode,
            "authentication_required": not (demo or local_no_auth),
            "data_source": "accounting" if accounting_db else "telemetry",
        }

    @app.get("/api/analytics")
    async def analytics(runs=Depends(selected)):
        if isinstance(runs,AccountingQuery):
            return {**await runs.payload(),"mode":mode,"generated_at":datetime.now(timezone.utc).isoformat(),"reporting_timezone":"UTC","data_source":"accounting","last_import":None}
        return {
            **payload(runs),
            "mode": mode,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "reporting_timezone": "UTC",
            "last_import": None if accounting_db else store.metadata("last_import"),
            "data_source": "accounting" if accounting_db else "telemetry",
            "range": {
                "start": min((r.started_at for r in runs), default=None),
                "end": max((r.started_at for r in runs), default=None),
            },
        }

    @app.get("/api/options")
    async def options(runs=Depends(selected)):
        if isinstance(runs,AccountingQuery):
            return {**await read_directory(scopes),"models":await runs.models()}
        firms, companies, models = {}, {}, set()
        for run in runs:
            firms.setdefault(run.firm_id, run.customer)
            companies.setdefault(
                run.company_id,
                {"id": run.company_id, "name": run.company, "firm_id": run.firm_id},
            )
            models.update(call.requested_model for call in run.calls)
        directory = {
            "customers": [{"id": key, "name": value} for key, value in firms.items()],
            "companies": list(companies.values()),
        }
        if accounting_db:
            try:
                directory = await read_directory(scopes)
            except AccountingSourceError as exc:
                raise HTTPException(503, str(exc)) from None
        return {**directory, "models": sorted(models)}

    @app.get("/api/documents")
    async def documents(
        runs=Depends(selected),
        offset: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=100),
    ):
        if isinstance(runs,AccountingQuery):
            return await runs.page(offset,limit)
        return {
            "total": len(runs),
            "items": [
                {
                    **r.model_dump(mode="json", exclude={"calls"}),
                    "totals": {
                        **run_totals(r),
                        "cost_usd": str(run_totals(r)["cost_usd"]),
                    },
                }
                for r in runs[offset : offset + limit]
            ],
        }

    @app.get("/api/documents/{run_id}")
    async def document(run_id: str, _=Depends(authorized)):
        if accounting_db:
            try:
                detail=await AccountingQuery(scopes).detail(run_id)
                if not detail: raise HTTPException(404,"Document not found")
                return detail
            except AccountingSourceError as exc:
                raise HTTPException(503, str(exc)) from None
        else:
            run = store.get(run_id, scopes)
        if run is None:
            raise HTTPException(404, "Document run not found")
        return {
            **run.model_dump(mode="json"),
            "totals": {**run_totals(run), "cost_usd": str(run_totals(run)["cost_usd"])},
        }

    @app.get("/api/formats")
    async def formats(runs=Depends(selected)):
        if isinstance(runs,AccountingQuery):
            return await runs.formats()
        groups = {}
        for run in runs:
            if run.recipe:
                key = (run.firm_id, run.company_id, run.recipe.id)
                if key not in groups:
                    groups[key] = {
                        **run.recipe.model_dump(),
                        "customer": run.customer,
                        "company": run.company,
                        "runs": 0,
                        "review_runs": 0,
                        "last_seen": run.started_at.isoformat(),
                    }
                groups[key]["runs"] += 1
                groups[key]["review_runs"] += run.status == "review"
        return {
            "items": list(groups.values()),
            "basis": "Configurations observed in the selected document runs; not a complete registry inventory.",
        }

    @app.get("/api/runtime")
    async def runtime(runs=Depends(selected)):
        if isinstance(runs,AccountingQuery):
            return {"mode":mode,"data_source":"accounting","runs":int((await runs.counts())[0]["runs"]),"limits":{"maximum_query_runs":None,"drill_down_page":100},"source":"Durable job and provider-attempt records; use accounting readiness for worker health."}
        latest = runs[0] if runs else None
        return {
            "mode": mode,
            "observed_at": latest.started_at if latest else None,
            "strategy": latest.strategy if latest else None,
            "model": latest.model if latest else None,
            "full_ai_enabled": latest.full_ai_enabled if latest else None,
            "source": "Latest selected run snapshot; not a live health check of accounting workers.",
            "telemetry_complete_runs": sum(r.telemetry_complete for r in runs),
            "runs": len(runs),
            "last_import": None if accounting_db else store.metadata("last_import"),
            "data_source": "accounting" if accounting_db else "telemetry",
            "limits": {"maximum_query_runs": 10000, "ingestion_bytes": 4 * 1024 * 1024},
        }

    @app.post("/api/ingest", status_code=201)
    async def ingest(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(security),
    ):
        if (
            demo
            or not write_key
            or len(write_key) < 32
            or not credentials
            or not hmac.compare_digest(
                credentials.credentials.encode(), write_key.encode()
            )
        ):
            raise HTTPException(403, "Telemetry ingestion is not authorized")
        if accounting_db:
            raise HTTPException(
                409,
                "Accounting database mode reads saved statements directly; standalone ingestion requires telemetry mode",
            )
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 4 * 1024 * 1024:
                raise HTTPException(413, "Telemetry record exceeds 4 MiB")
        try:
            run = Run.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(
                422, "Invalid telemetry record; use the documented Run schema"
            ) from None
        if run.provenance != "telemetry" or (
            scopes is not None and run.firm_id not in scopes
        ):
            raise HTTPException(403, "Telemetry scope is not allowed")
        try:
            changed = store.save(run)
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None
        return {"id": run.id, "changed": changed}

    @app.get("/api/export")
    def export(runs=Depends(selected)):
        if isinstance(runs,AccountingQuery):
            async def chunks():
                yield 'run_id,filename,status,input_tokens,output_tokens,thinking_tokens,known_cost_usd\r\n'
                async for row in runs.export_rows():
                    buffer=io.StringIO(); writer=csv.writer(buffer)
                    cells=[row[k] for k in ('id','filename','status','input_tokens','output_tokens','thinking_tokens','cost_usd')]
                    writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in cells])
                    yield buffer.getvalue()
            return StreamingResponse(chunks(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="accounting-usage.csv"'})
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(
            [
                "run_id",
                "customer",
                "company",
                "filename",
                "input_type",
                "status",
                "pages",
                "input_tokens_known",
                "output_tokens_known",
                "thinking_tokens_known",
                "known_cost_usd",
                "cost_complete",
                "duration_seconds",
            ]
        )
        for run in runs:
            t = run_totals(run)
            row = [
                run.id,
                run.customer,
                run.company,
                run.filename,
                run.input_type,
                run.status,
                run.pages,
                t["input_tokens"],
                t["output_tokens"],
                t["thinking_tokens"],
                t["cost_usd"],
                t["cost_usd_complete"],
                run.duration_seconds,
            ]
            writer.writerow(
                [
                    "'" + v
                    if isinstance(v, str)
                    and v.lstrip().startswith(("=", "+", "-", "@", "\t", "\r"))
                    else v
                    for v in row
                ]
            )
        store.audit("export", f"{len(runs)} runs")
        return Response(
            stream.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="accounting-ops.csv"'
            },
        )

    return app
