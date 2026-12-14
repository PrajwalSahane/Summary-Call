"""SQLite keeps the dashboard independent of the accounting database."""

import json
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from dashboard.models import Run
from dashboard.analytics import filter_runs


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).touch(mode=0o600, exist_ok=True)
        Path(path).chmod(0o600)
        with self.connect() as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, firm_id TEXT NOT NULL,
                    company_id TEXT NOT NULL, started_at TEXT NOT NULL, input_type TEXT NOT NULL,
                    status TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runs_scope_date ON runs(firm_id,started_at,id);
                CREATE INDEX IF NOT EXISTS runs_date ON runs(started_at,id);
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP,
                    action TEXT NOT NULL, reference TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def save(self, run, *, imported=False):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                "SELECT payload,revision,firm_id,company_id FROM runs WHERE id=?",
                (run.id,),
            ).fetchone()
            if old:
                if (old["firm_id"], old["company_id"]) != (run.firm_id, run.company_id):
                    raise Conflict("run ownership cannot change")
                previous = Run.model_validate_json(old["payload"])
                if previous.model_dump(exclude={"revision"}) == run.model_dump(
                    exclude={"revision"}
                ):
                    return False
                if imported:
                    run = run.model_copy(update={"revision": old["revision"] + 1})
                elif run.revision <= old["revision"]:
                    raise Conflict("use a higher revision for changed run evidence")
            conn.execute(
                "INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?,?)",
                (
                    run.id,
                    run.revision,
                    run.firm_id,
                    run.company_id,
                    run.started_at.isoformat(),
                    run.input_type,
                    run.status,
                    run.model_dump_json(),
                ),
            )
            conn.execute(
                "INSERT INTO audit(action,reference) VALUES(?,?)",
                ("import" if imported else "ingest", run.id),
            )
        return True

    def read(
        self,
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
    ):
        clauses, params = [], []
        for column, value, op in [
            ("started_at", start, ">="),
            ("started_at", end, "<"),
            ("firm_id", customer, "="),
            ("company_id", company, "="),
            ("input_type", input_type, "="),
            ("status", status, "="),
        ]:
            if value:
                clauses.append(f"{column}{op}?")
                params.append(value)
        if scopes is not None:
            if not scopes:
                return []
            clauses.append("firm_id IN (" + ",".join("?" for _ in scopes) + ")")
            params.extend(sorted(scopes))
        # ponytail: limit aggregation to 10,000 runs; add SQL rollups when this ceiling is routinely reached.
        query = "SELECT payload FROM runs" + (
            " WHERE " + " AND ".join(clauses) if clauses else ""
        )
        with self.connect() as conn:
            rows = conn.execute(
                query + " ORDER BY started_at DESC,id DESC LIMIT 10001", params
            ).fetchall()
        if len(rows) > 10000:
            raise ValueError(
                "More than 10,000 runs match. Narrow the date range or customer."
            )
        runs = [Run.model_validate_json(row["payload"]) for row in rows]
        return filter_runs(runs, search=search, model=model)

    def get(self, identifier, scopes):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT payload FROM runs WHERE id=?", (identifier,)
            ).fetchone()
        if row:
            run = Run.model_validate_json(row["payload"])
            if scopes is None or run.firm_id in scopes:
                return run
        return None

    def metadata(self, key, value=None):
        with self.connect() as conn:
            if value is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO metadata VALUES(?,?)",
                    (key, json.dumps(value)),
                )
                return value
            row = conn.execute(
                "SELECT value FROM metadata WHERE key=?", (key,)
            ).fetchone()
            return json.loads(row["value"]) if row else None

    def audit(self, action, reference):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit(action,reference) VALUES(?,?)", (action, reference)
            )
