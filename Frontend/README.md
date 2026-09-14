# GodValley frontend

React/Vite accounting workspace for godvalley.ai. Use Node 24 LTS and the committed package lock.

## Development

Run `npm ci` and `npm run dev`. Vite serves the frontend on port 5173 and proxies
API requests according to `vite.config.js`. The backend requires a configured
PostgreSQL database; use a disposable database for testing.

Copy `.env.example` to `.env` for public build-time settings. Never put credentials
in `VITE_*` variables. `src/config.js` owns their parsing and defaults; backend
secrets stay outside the frontend. See [configuration ownership](../Docs/CONFIGURATION.md).

## Quality checks

Run `npm run lint`, `npm test`, and `npm run build`. The build also checks page
exports and enforces the startup JavaScript budget. Backend checks are
`uv run ruff check .` and `uv run pytest` from the repository root.

## Isolated browser preview

Build this frontend, then set `ACCOUNTING_TEST_DATABASE_URL` to an explicitly
disposable PostgreSQL database and run `uv run python scripts/ui_demo.py` from the
repository root. The real app is served at http://127.0.0.1:5176 with generated
records and printed demo credentials. The script ignores `.env` and removes its
private schema/uploads on clean shutdown. Keep the Tally bridge disconnected and
use only synthetic files. Do not run this script against a production database.

## Design and release references

- [UI delivery and verification](../Docs/UI_DELIVERY.md)
- [Quality and release plan](../Docs/QUALITY_RELEASE_PLAN.md)
- [Code quality rules and performance work](../Docs/CODE_QUALITY_PLAN.md)

Use shared typography, surface and spacing tokens; reuse the existing components
before adding dependencies. Preserve server authorization, source evidence,
revision checks and explicit verification when changing an accounting flow.
