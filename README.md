# GodValley accounting workspace

Accounting automation for [godvalley.ai](https://godvalley.ai).

FastAPI/PostgreSQL application with a React frontend and a local Windows bridge for Tally.

The initial release supports bank statement processing, review/editing, export and Tally posting. Company/ledger setup, authentication, team access and secure billing support this workflow. Research notes and extraction experiments live under `research/` and are not part of the application package or the default test run.

## Development

Use Node.js 24 LTS for the frontend (the recommended patch is in `.node-version`).

1. Configure the backend using `.env.example`; PostgreSQL is required. Keep non-secret
   operational defaults in `config.toml`. See [configuration ownership and precedence](Docs/CONFIGURATION.md).
2. Install backend dependencies with `uv sync --locked`.
3. Start the backend with `uv run uvicorn main:app --reload`.
4. In `Frontend`, run `npm ci` and `npm run dev`.
5. Follow [the bridge setup guide](tally-bridge-app/README.md) on the Windows PC running Tally.

Never point development/tests at a production database. Application startup initializes the schema.

## Workflows

- **Statements:** upload PDF/CSV/XLSX/XLS, review extracted rows, verify and post.
- **Manage masters:** create or edit ledgers in a bound Tally company.

## Tests

Development tools are locked in the `dev` dependency group. Run `uv sync --locked`, then:

```sh
uv run ruff check .
uv run pytest -q
npm --prefix Frontend run lint
npm --prefix Frontend test
npm --prefix Frontend run build
```

The optional PostgreSQL tests require `ACCOUNTING_TEST_DATABASE_URL` pointing to an explicitly disposable database. They create and drop temporary schemas; never provide a production URL.

Run `uv run python scripts/check_config.py` to validate configuration without
connecting to providers or the database. The [September configuration/code audit](Docs/CODE_AUDIT_2026_09.md)
records the latest bank-only test results, cleanup, measurements and market recommendations.

See [implementation plan](Docs/IMPLEMENTATION_PLAN.md) and [delivery status, limitations and release gates](Docs/DELIVERY_STATUS.md).


The [code quality plan](Docs/CODE_QUALITY_PLAN.md) records measured improvements,
verification results and the order of larger refactors. `AGENTS.md` applies the
necessity test to future changes. Frontend builds enforce a 150 kB gzip budget for
startup JavaScript, including all static imports. Run `npm --prefix Frontend run lint` to check React component contracts. Production builds use `uv sync --locked --no-dev`, and the
Render start command uses `--no-sync` to avoid installing development tools again.
