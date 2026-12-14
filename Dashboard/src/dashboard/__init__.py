"""Accounting Ops standalone backend CLI."""

import argparse
import asyncio
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Independent Accounting Ops backend")
    sub = parser.add_subparsers(dest="command", required=True)
    server = sub.add_parser("serve")
    server.add_argument(
        "--demo",
        action="store_true",
        help="Isolated synthetic database; no real imports or writes",
    )
    server.add_argument("--port", type=int, default=8011)
    server.add_argument("--host", default="127.0.0.1")
    importer = sub.add_parser("import-accounting")
    importer.add_argument("--days", type=int, default=90)
    args = parser.parse_args()
    if args.command == "serve":
        if (
            args.demo or os.environ.get("DASHBOARD_LOCAL_NO_AUTH") == "1"
        ) and args.host not in ("127.0.0.1", "localhost", "::1"):
            parser.error("Demo and local no-key modes must bind to loopback")
        import uvicorn
        from dashboard.api import create_app

        uvicorn.run(
            create_app(demo=args.demo), host=args.host, port=args.port, log_level="info"
        )
    else:
        from dashboard.import_accounting import import_accounting
        from dashboard.store import Store

        if not 1 <= args.days <= 3650:
            parser.error("--days must be between 1 and 3650")
        configured = os.environ.get("DASHBOARD_ALLOWED_FIRMS")
        if not configured:
            parser.error(
                "Set DASHBOARD_ALLOWED_FIRMS to specific IDs, or explicitly * for platform access"
            )
        scopes = None if configured == "*" else set(configured.split(","))
        path = os.environ.get(
            "DASHBOARD_DB",
            str(Path(__file__).resolve().parents[2] / "var" / "dashboard.sqlite3"),
        )
        try:
            result = asyncio.run(
                import_accounting(Store(path), days=args.days, scopes=scopes)
            )
        except Exception as exc:
            # Database connection exceptions may contain credentials; never echo them.
            parser.exit(
                1,
                f"Import failed ({type(exc).__name__}). Check connection, read-only grants, scope and date range.\n",
            )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
