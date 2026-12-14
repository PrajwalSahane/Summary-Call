"""Security and accounting boundaries; all data is synthetic and locally disposable."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from dashboard.analytics import resources, summarize
from dashboard.api import create_app
from dashboard.import_accounting import classify, import_accounting, statement_run
from dashboard.models import Call, Run
from dashboard.store import Store

NOW = datetime(2026, 10, 4, 8, tzinfo=timezone.utc)
READ_KEY, WRITE_KEY = "read-" + "a" * 40, "write-" + "b" * 40


def run(identifier="one", **updates):
    data = dict(
        id=identifier,
        source_id="pdf-" + identifier,
        firm_id="1",
        customer="Example Firm",
        company_id="10",
        company="Example Company",
        filename="example.pdf",
        started_at=NOW,
        input_type="scanned",
        classification_basis="synthetic_test",
        pages=2,
        scanned_pages=2,
        status="complete",
        duration_seconds=10,
        telemetry_complete=True,
        calls=[
            Call(
                id="call-" + identifier,
                provider="example",
                requested_model="model-a",
                input_tokens=100,
                output_tokens=30,
                thinking_tokens=20,
                cached_input_tokens=25,
                cost_usd=Decimal(".01"),
                cost_basis="reported",
            )
        ],
    )
    data.update(updates)
    return Run(**data)


def test_tokens_cache_unknowns_and_retry_identity():
    first = run()
    cached = Call(
        id="cached",
        status="cached",
        requests=0,
        input_tokens=0,
        output_tokens=0,
        thinking_tokens=0,
        cost_usd=0,
        cost_basis="not_applicable",
    )
    failed = run(
        "retry",
        source_id=first.source_id,
        started_at=NOW + timedelta(seconds=30),
        input_type="unknown",
        status="failed",
        calls=[Call(id="timeout", status="unknown"), cached],
    )
    result = summarize([first, failed])
    assert (result["runs"], result["documents"]) == (2, 1)
    assert sum(value["documents"] for value in result["input_types"].values()) == 1
    assert result["input_types"]["unknown"]["documents"] == 1
    assert (
        result["total_known_tokens"] == 150
    )  # 25 cached-input tokens are already in 100 input.
    assert result["tokens"]["thinking_tokens"] == {"known": 20, "complete_runs": 1}
    assert result["requests"] == 2 and result["cached_stages"] == 1
    assert result["known_cost_usd"] == "0.0100000000"
    assert result["cost_complete_runs"] == 1 and result["unknown_cost_records"] == 1


def test_scanned_averages_use_matching_samples_and_weighted_pages():
    rows = [
        run(),
        run("large", pages=8, scanned_pages=8, duration_seconds=30),
        run(
            "missing",
            pages=100,
            scanned_pages=100,
            duration_seconds=None,
            calls=[Call(id="unknown")],
        ),
        run("blocked", status="blocked", duration_seconds=0, calls=[]),
    ]
    scan = next(r for r in resources(rows) if r["input_type"] == "scanned")
    assert (scan["runs"], scan["processed_runs"], scan["blocked_runs"]) == (4, 3, 1)
    time = scan["averages"]["duration_seconds"]
    assert time == {
        "average": 20.0,
        "samples": 2,
        "eligible": 3,
        "per_page": 4.0,
        "measured_pages": 10,
    }
    assert scan["averages"]["cost_usd"]["samples"] == 2
    assert Decimal(scan["averages"]["cost_usd"]["average"]) == Decimal(".01")
    assert scan["averages"]["thinking_tokens"]["average"] == 20
    assert scan["averages"]["cpu_seconds"]["average"] is None
    assert (
        resources([run(calls=[], telemetry_complete=True)])[1]["averages"][
            "input_tokens"
        ]["average"]
        == 0
    )
    assert (
        resources([run(calls=[], telemetry_complete=False)])[1]["averages"][
            "input_tokens"
        ]["average"]
        is None
    )


def test_telemetry_invariants_reject_misleading_resource_and_cache_values():
    with pytest.raises(ValidationError):
        run(cpu_seconds=4)
    with pytest.raises(ValidationError):
        Call(id="bad", input_tokens=10, cached_input_tokens=11)
    with pytest.raises(ValidationError):
        Call(id="bad", status="cached", requests=1)
    with pytest.raises(ValidationError):
        Call(id="bad", cost_usd=".001", cost_basis="not_applicable")
    with pytest.raises(ValidationError):
        run(started_at=NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        run(calls=[Call(id="duplicate"), Call(id="duplicate")])
    with pytest.raises(ValidationError):
        run(scanned_pages=3)


def test_internal_api_scope_ingest_revision_and_safe_export(tmp_path):
    app = create_app(
        path=tmp_path / "ops.db", read_key=READ_KEY, write_key=WRITE_KEY, scopes={"1"}
    )
    app.state.store.save(
        run("other", firm_id="2", customer="Hidden Firm", company_id="20")
    )
    data = run(filename='=HYPERLINK("https://invalid.example")').model_dump(mode="json")
    with TestClient(app) as client:
        read, write = (
            {"Authorization": "Bearer " + READ_KEY},
            {"Authorization": "Bearer " + WRITE_KEY},
        )
        assert client.get("/api/analytics").status_code == 401
        assert (
            client.get(
                "/api/analytics", headers={"Authorization": b"Bearer \xff"}
            ).status_code
            == 401
        )
        assert client.post("/api/ingest", headers=read, json=data).status_code == 403
        assert (
            client.post("/api/ingest", headers=write, json=data).json()["changed"]
            is True
        )
        assert (
            client.post("/api/ingest", headers=write, json=data).json()["changed"]
            is False
        )
        data["status"] = "review"
        assert client.post("/api/ingest", headers=write, json=data).status_code == 409
        data["revision"] = 2
        assert client.post("/api/ingest", headers=write, json=data).status_code == 201
        data["firm_id"] = "2"
        assert client.post("/api/ingest", headers=write, json=data).status_code == 403
        data["firm_id"], data["company_id"], data["revision"] = "1", "11", 3
        assert client.post("/api/ingest", headers=write, json=data).status_code == 409
        assert client.get("/api/documents/other", headers=read).status_code == 404
        for route in (
            "analytics",
            "documents",
            "options",
            "formats",
            "runtime",
            "export",
        ):
            response = client.get("/api/" + route, headers=read)
            assert response.status_code == 200, response.text
            assert "Hidden Firm" not in response.text
            assert response.headers["cache-control"] == "no-store"
        assert (
            client.get("/api/analytics?customer=2", headers=read).json()["summary"][
                "runs"
            ]
            == 0
        )
        assert (
            client.get(
                "/api/analytics?start=2026-10-05&end=2026-10-04", headers=read
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/analytics?start=2026-10-04&end=2026-10-04", headers=read
            ).json()["summary"]["runs"]
            == 1
        )
        assert (
            client.get("/api/documents?search=no-match", headers=read).json()["total"]
            == 0
        )
        assert (
            client.get("/api/documents/one", headers=read).json()["totals"]["cost_usd"]
            == "0.01"
        )
        assert "'=HYPERLINK" in client.get("/api/export", headers=read).text
        invalid = client.post(
            "/api/ingest", headers=write, json={"private_secret": "must-not-echo"}
        )
        assert invalid.status_code == 422 and "must-not-echo" not in invalid.text
        assert (
            client.post(
                "/api/ingest", headers=write, content=b"x" * (4 * 1024 * 1024 + 1)
            ).status_code
            == 413
        )
    with app.state.store.connect() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM audit WHERE action='export'").fetchone()[
                0
            ]
            == 2
        )


def test_demo_cannot_mix_with_live_or_accept_ingestion(tmp_path):
    path = tmp_path / "demo.db"
    app = create_app(path=path, demo=True)
    with TestClient(app) as client:
        assert client.get("/api/analytics").json()["summary"]["runs"] == 112
        assert (
            client.post("/api/ingest", json=run().model_dump(mode="json")).status_code
            == 403
        )
    with pytest.raises(ValueError, match="different database"):
        create_app(path=path, read_key=READ_KEY, scopes={"1"})


def statement(**updates):
    data = dict(
        id=7,
        firm_id=1,
        company_id=10,
        customer="Example Firm",
        company="Example Company",
        file_name="sample.pdf",
        created_at=NOW,
        status="ready",
        total=20,
        validation_report_json={},
        ocr_page_count=4,
        genai_prompt_tokens=500,
        genai_output_tokens=100,
        genai_thinking_tokens=20,
    )
    data.update(updates)
    return data


def test_import_classification_requires_all_source_pages_not_ocr_billing():
    assert statement_run(statement()).input_type == "unknown"
    assert statement_run(statement()).ocr_pages is None
    reviewed = statement_run(
        statement(
            validation_report_json={
                "review": {"posting_blockers": ["source"], "source_sha256": "a" * 64}
            }
        )
    )
    assert reviewed.status == "review" and reviewed.source_id == "a" * 64
    assert classify({"page_count": 2, "pages": [{"page": 1, "method": "text"}]}) == (
        "unknown",
        None,
    )
    assert classify(
        {"page_count": 2, "pages": [{"page": 1, "method": "text"}] * 2}
    ) == ("unknown", None)
    assert classify(
        {
            "page_count": 2,
            "pages": [{"page": 1, "method": "text"}, {"page": 2, "method": "ocr"}],
        }
    ) == ("mixed", 1)
    extraction = {
        "method": "local",
        "page_count": 1,
        "pages": [{"page": 1, "method": "text"}],
        "recipe": {
            "engine": "pdfplumber-1",
            "cache_state": "hit",
            "recipe_id": "r-1",
            "stages": [
                {
                    "phase": "summary",
                    "provider": "example",
                    "model": "model-a",
                    "tokens": {"prompt": 100, "output": 30, "thinking": 20},
                    "requests": 1,
                }
            ],
        },
    }
    imported = statement_run(
        statement(validation_report_json={"extraction": extraction})
    )
    assert imported.input_type == "digital" and imported.route == "learned"
    assert imported.calls[0].input_tokens == 100
    assert imported.calls[0].evidence == "stage_aggregate"
    assert not imported.telemetry_complete and imported.cpu_seconds is None
    extraction["config_attempt"] = extraction.pop("recipe")
    fallback = statement_run(
        statement(validation_report_json={"extraction": extraction})
    )
    assert len(fallback.calls) == 1 and fallback.calls[0].input_tokens == 500
    assert (
        fallback.calls[0].requests is None
    )  # Historical aggregate is not one real attempt.


@pytest.mark.asyncio
async def test_import_uses_read_only_connection_and_is_repeatable(
    tmp_path, monkeypatch
):
    # This mock DSN is never sent to a real database.
    monkeypatch.setenv(
        "DASHBOARD_SOURCE_DATABASE_URL", "postgresql://synthetic.invalid/disposable"
    )
    connection = AsyncMock()
    transaction = AsyncMock()
    connection.transaction = lambda **kw: (
        transaction if kw == {"readonly": True} else None
    )
    connection.fetch.return_value = [statement()]
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr("dashboard.import_accounting.asyncpg.connect", connect)
    store = Store(tmp_path / "import.db")
    first = await import_accounting(store, scopes={"1"})
    second = await import_accounting(store, scopes={"1"})
    assert (first["changed"], second["changed"]) == (1, 0)
    assert (
        connect.call_args.kwargs["server_settings"]["default_transaction_read_only"]
        == "on"
    )
    assert connection.fetch.call_args.args[2] == [1]
    assert "JOIN firms" in connection.fetch.call_args.args[0]
    assert connection.close.await_count == 2


@pytest.mark.asyncio
async def test_shared_database_reads_are_scoped_read_only_and_closed(monkeypatch):
    from dashboard.accounting_source import read_accounting

    monkeypatch.setattr(
        "dashboard.accounting_source.connection_options",
        lambda: {"dsn": "postgresql://synthetic.invalid/disposable"},
    )
    connection = AsyncMock()
    transaction = AsyncMock()
    connection.transaction = lambda **kw: (
        transaction if kw == {"readonly": True} else None
    )
    connection.fetch.return_value = [statement()]
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr("dashboard.accounting_source.asyncpg.connect", connect)
    rows = await read_accounting(
        {"1"}, start="2026-10-01", end="2026-10-05", company="10"
    )
    assert len(rows) == 1 and rows[0].provenance == "accounting_database"
    sql, *params = connection.fetch.call_args.args
    assert "JOIN firms" in sql and "c.firm_id::text=ANY($4::text[])" in sql
    assert "s.created_at>=$1" in sql and "s.created_at<$2" in sql
    assert params == [
        datetime(2026, 10, 1, tzinfo=timezone.utc),
        datetime(2026, 10, 5, tzinfo=timezone.utc),
        "10",
        ["1"],
    ]
    assert connect.call_args.kwargs["server_settings"] == {
        "default_transaction_read_only": "on", "jit": "off"
    }
    assert connect.call_args.kwargs["statement_cache_size"] == 0
    connection.close.assert_awaited_once_with(timeout=5)
    assert connection.execute.call_count == 0
    connection.fetch.return_value = [statement()] * 10001
    with pytest.raises(ValueError, match="10,000"):
        await read_accounting({"1"})
    before = connect.await_count
    assert await read_accounting(set()) == []
    assert await read_accounting({"1"}, identifier="non-accounting-record") == []
    assert connect.await_count == before


def test_shared_database_api_observes_changes_and_removals_without_import(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DASHBOARD_DATA_SOURCE", "accounting")
    monkeypatch.setattr(
        "dashboard.accounting_source.connection_options",
        lambda: {"dsn": "postgresql://synthetic.invalid/disposable"},
    )
    connection = AsyncMock()
    transaction = AsyncMock()
    connection.transaction = lambda **kw: (
        transaction if kw == {"readonly": True} else None
    )
    connection.fetch.return_value = [statement()]
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr("dashboard.accounting_source.asyncpg.connect", connect)
    directory = [
        {
            "firm_id": "1",
            "customer": "Example Firm",
            "company_id": "10",
            "company": "Example Company",
        }
    ]
    connection.fetch.side_effect = lambda sql, *args: (
        directory if "FROM firms f" in sql else connection.fetch.return_value
    )
    # Exercise the live API boundary with changing aggregate/page results; the
    # disposable PostgreSQL repair tests cover the actual aggregate SQL at scale.
    from dashboard.accounting_queries import AccountingQuery
    from dashboard.import_accounting import statement_run
    from dashboard.analytics import payload
    async def aggregate(query):
        assert query.params[0]==['1']
        return payload([statement_run(row) for row in connection.fetch.return_value])
    async def page(query,offset=0,limit=30,identifier=None):
        rows=[statement_run(row) for row in connection.fetch.return_value]
        if identifier:rows=[row for row in rows if row.id==identifier]
        return {'total':len(rows),'items':[row.model_dump(mode='json') for row in rows[offset:offset+limit]]}
    async def detail(query,identifier):
        result=await page(query,identifier=identifier)
        return result['items'][0] if result['items'] else None
    async def counts(query,*args):return [{'runs':len(connection.fetch.return_value)}]
    monkeypatch.setattr(AccountingQuery,'payload',aggregate)
    monkeypatch.setattr(AccountingQuery,'page',page)
    monkeypatch.setattr(AccountingQuery,'detail',detail)
    monkeypatch.setattr(AccountingQuery,'counts',counts)
    monkeypatch.setattr(AccountingQuery,'formats',AsyncMock(return_value={'items':[]}))
    monkeypatch.setattr(AccountingQuery,'models',AsyncMock(return_value=[]))
    async def exported(query):
        for row in connection.fetch.return_value:
            yield dict(id='accounting-statement-'+str(row['id']),filename=row['file_name'],status='complete',input_tokens=row['genai_prompt_tokens'],output_tokens=0,thinking_tokens=0,cost_usd='0')
    monkeypatch.setattr(AccountingQuery,'export_rows',exported)
    app = create_app(
        path=tmp_path / "live.db", read_key=READ_KEY, write_key=WRITE_KEY, scopes={"1"}
    )
    app.state.store.save(run("old-snapshot"))
    headers = {"Authorization": "Bearer " + READ_KEY}
    with TestClient(app) as client:
        assert client.get("/api/analytics").status_code == 401
        assert connect.await_count == 0
        first = client.get("/api/analytics", headers=headers).json()
        assert first["data_source"] == "accounting" and first["summary"]["runs"] == 1
        assert first["summary"]["tokens"]["input_tokens"]["known"] == 500
        connection.fetch.return_value = [
            statement(genai_prompt_tokens=900),
            statement(id=8),
        ]
        updated = client.get("/api/analytics", headers=headers).json()
        assert updated["summary"]["runs"] == 2
        assert updated["summary"]["tokens"]["input_tokens"]["known"] == 1400
        connection.fetch.return_value = [statement(id=8)]
        assert client.get("/api/documents", headers=headers).json()["total"] == 1
        for endpoint in ("options", "formats", "runtime", "export"):
            assert client.get("/api/" + endpoint, headers=headers).status_code == 200
        response = client.get("/api/documents/accounting-statement-8", headers=headers)
        assert (
            response.status_code == 200
            and response.json()["id"] == "accounting-statement-8"
        )
        # Detail lookup stays within the authorized AccountingQuery.
        assert (
            client.get("/api/documents/old-snapshot", headers=headers).status_code
            == 404
        )
        connection.fetch.return_value = []
        empty = client.get("/api/analytics?customer=1", headers=headers).json()[
            "summary"
        ]
        assert empty["runs"] == empty["documents"] == empty["total_known_tokens"] == 0
        options = client.get("/api/options", headers=headers).json()
        assert options["customers"] == [{"id": "1", "name": "Example Firm"}]
        assert options["companies"] == [
            {"id": "10", "name": "Example Company", "firm_id": "1"}
        ]
        response = client.post(
            "/api/ingest",
            headers={"Authorization": "Bearer " + WRITE_KEY},
            json=run().model_dump(mode="json"),
        )
        assert response.status_code == 409
        assert (
            len(app.state.store.read({"1"})) == 1
        )  # Shared reads create no local copies.


def test_shared_database_failure_is_visible_and_redacts_connection_details(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv("DASHBOARD_DATA_SOURCE", "accounting")
    monkeypatch.setattr(
        "dashboard.accounting_source.connection_options",
        lambda: {"dsn": "postgresql://synthetic.invalid/disposable"},
    )
    monkeypatch.setattr(
        "dashboard.accounting_source.asyncpg.connect",
        AsyncMock(side_effect=RuntimeError("private-password-must-not-leak")),
    )
    app = create_app(path=tmp_path / "failure.db", read_key=READ_KEY, scopes={"1"})
    with TestClient(app) as client:
        response = client.get(
            "/api/analytics", headers={"Authorization": "Bearer " + READ_KEY}
        )
        assert response.status_code == 503
        assert "Cannot read the accounting database" in response.text
        assert (
            "private-password" not in response.text
            and "private-password" not in caplog.text
        )


def test_local_no_key_mode_keeps_scope_and_write_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_LOCAL_NO_AUTH", "1")
    monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
    app = create_app(path=tmp_path / "local.db", scopes={"1"}, write_key=WRITE_KEY)
    app.state.store.save(run())
    app.state.store.save(run("hidden", firm_id="2", company_id="20"))
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        assert client.get("/api/health").json()["authentication_required"] is False
        for route in (
            "analytics",
            "documents",
            "documents/one",
            "options",
            "formats",
            "runtime",
            "export",
        ):
            response = client.get("/api/" + route)
            assert response.status_code == 200, response.text
            assert "hidden" not in response.text
        assert client.get("/api/documents").json()["total"] == 1
        assert client.get("/api/documents/hidden").status_code == 404
        assert (
            client.post("/api/ingest", json=run().model_dump(mode="json")).status_code
            == 403
        )
    with TestClient(app, client=("192.0.2.1", 12345)) as client:
        assert client.get("/api/documents").status_code == 403
    monkeypatch.setenv("DASHBOARD_LOCAL_NO_AUTH", "0")
    with pytest.raises(ValueError, match="DASHBOARD_API_KEY"):
        create_app(path=tmp_path / "locked.db", scopes={"1"})


@pytest.mark.asyncio
async def test_directory_keeps_empty_firms_and_enforces_scope(monkeypatch):
    from dashboard.accounting_source import read_directory

    read = AsyncMock(
        return_value=[
            {
                "firm_id": "1",
                "customer": "Empty Firm",
                "company_id": None,
                "company": None,
            },
            {
                "firm_id": "2",
                "customer": "Firm",
                "company_id": "10",
                "company": "Empty Company",
            },
        ]
    )
    monkeypatch.setattr("dashboard.accounting_source._read_rows", read)
    directory = await read_directory({"1", "2"})
    assert directory["customers"] == [
        {"id": "1", "name": "Empty Firm"},
        {"id": "2", "name": "Firm"},
    ]
    assert directory["companies"] == [
        {"id": "10", "name": "Empty Company", "firm_id": "2"}
    ]
    sql, ids = read.call_args.args
    assert "LEFT JOIN companies" in sql and "WHERE f.id::text=ANY($1::text[])" in sql
    assert ids == ["1", "2"]
    assert await read_directory(set()) == {"customers": [], "companies": []}
    assert read.await_count == 1
