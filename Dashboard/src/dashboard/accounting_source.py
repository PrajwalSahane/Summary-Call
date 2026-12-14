"""Read current statements from the accounting database without migrations or writes."""

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys

import asyncpg

from dashboard.analytics import filter_runs
from dashboard.import_accounting import statement_run

logger = logging.getLogger(__name__)


class AccountingSourceError(RuntimeError):
    """A safe public error; connection details must never reach the browser."""


def connection_options():
    dsn = os.environ.get("DASHBOARD_SOURCE_DATABASE_URL")
    if dsn:
        return {"dsn": dsn}
    # Reuse the accounting app's credential precedence, escaping and SSL rules.
    # Importing these helpers does not create its pool or run schema migrations.
    root = str(Path(__file__).resolve().parents[3])
    if root not in sys.path:
        sys.path.insert(0, root)
    from Database.supabasedb import _connection_params, _ssl_for_host
    from settings import get_settings

    options = _connection_params()
    options["ssl"] = _ssl_for_host(options["host"], get_settings().DATABASE_URL)
    return options


async def read_accounting(
    scopes,
    *,
    start=None,
    end=None,
    customer=None,
    company=None,
    input_type=None,
    status=None,
    search=None,
    model=None,
    identifier=None,
):
    if scopes is not None and not scopes:
        return []
    if identifier is not None and (
        not identifier.startswith("accounting-statement-")
        or not identifier.removeprefix("accounting-statement-").isdigit()
    ):
        return []
    clauses, params = [], []
    for column, value, op in (
        ("s.created_at", start, ">="),
        ("s.created_at", end, "<"),
        ("c.firm_id::text", customer, "="),
        ("s.company_id::text", company, "="),
        (
            "s.id::text",
            identifier.removeprefix("accounting-statement-") if identifier else None,
            "=",
        ),
    ):
        if value is not None:
            if column == "s.created_at" and isinstance(value, str):
                value = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
            params.append(value)
            clauses.append(f"{column}{op}${len(params)}")
    if scopes is not None:
        params.append(sorted(scopes))
        clauses.append(f"c.firm_id::text=ANY(${len(params)}::text[])")
    sql = (
        """
        SELECT s.id,s.company_id,s.file_name,s.created_at,s.status,s.total,
               s.validation_report_json,s.ocr_page_count,s.genai_prompt_tokens,
               s.genai_output_tokens,s.genai_thinking_tokens,c.firm_id,c.name AS company,f.name AS customer
        FROM statements s JOIN companies c ON c.id=s.company_id JOIN firms f ON f.id=c.firm_id
    """
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
        + " ORDER BY s.created_at DESC,s.id DESC LIMIT 10001"
    )
    rows = await _read_rows(sql, *params)
    if len(rows) > 10000:
        raise ValueError(
            "More than 10,000 statements match. Narrow the date range or customer."
        )
    try:
        runs = [
            statement_run(dict(row)).model_copy(
                update={"provenance": "accounting_database"}
            )
            for row in rows
        ]
    except Exception as exc:
        logger.warning(
            "Accounting statement normalization failed (%s)", type(exc).__name__
        )
        raise AccountingSourceError(
            "A saved statement has unsupported analytics metadata. Check the backend logs."
        ) from None
    return filter_runs(
        runs, input_type=input_type, status=status, search=search, model=model
    )


async def _read_rows(sql, *params):
    try:
        conn = await asyncpg.connect(
            **connection_options(),
            timeout=10,
            command_timeout=30,
            statement_cache_size=0,
            server_settings={"default_transaction_read_only": "on", "jit": "off"},
        )
        try:
            async with conn.transaction(readonly=True):
                rows = await conn.fetch(sql, *params)
        finally:
            await conn.close(timeout=5)
    except Exception as exc:
        logger.warning("Accounting database read failed (%s)", type(exc).__name__)
        raise AccountingSourceError(
            "Cannot read the accounting database. Check the backend connection configuration."
        ) from None
    return rows


async def read_directory(scopes):
    """Keep authorized firms and companies selectable after their last PDF is deleted."""
    if scopes is not None and not scopes:
        return {"customers": [], "companies": []}
    sql = """
        SELECT f.id::text AS firm_id,f.name AS customer,
               c.id::text AS company_id,c.name AS company
        FROM firms f LEFT JOIN companies c ON c.firm_id=f.id
    """
    params = []
    if scopes is not None:
        sql += " WHERE f.id::text=ANY($1::text[])"
        params.append(sorted(scopes))
    rows = await _read_rows(sql + " ORDER BY f.name,f.id,c.name,c.id", *params)
    firms, companies = {}, []
    for row in rows:
        firms[row["firm_id"]] = row["customer"]
        if row["company_id"] is not None:
            companies.append(
                {
                    "id": row["company_id"],
                    "name": row["company"],
                    "firm_id": row["firm_id"],
                }
            )
    return {
        "customers": [{"id": key, "name": value} for key, value in firms.items()],
        "companies": companies,
    }
