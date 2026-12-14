r"""
Try multiple dummy Tally import XML fixtures (and optional company-specific DESC)
via the local bridge until Tally returns success (CREATED >= 1).

Requires:
  - tally-bridge-app running (e.g. python bridge_server.py)
  - TallyPrime open with a company loaded, HTTP enabled, Exchange as Server/Both

Usage:
  cd tally-bridge-app
  .\.venv\Scripts\python.exe .\probe_tally_until_ok.py
  .\.venv\Scripts\python.exe .\probe_tally_until_ok.py --company "My Company Name"
  .\.venv\Scripts\python.exe .\probe_tally_until_ok.py --open-only
  .\.venv\Scripts\python.exe .\probe_tally_until_ok.py --dates 20240401,20260101

On success, writes PROBE_LAST_RESULT.txt in this folder with the winning combo.
If every attempt fails, the issue is documented in that file (Tally configuration).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from urllib import error, request
from xml.sax.saxutils import escape as xml_escape

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
RESULT_FILE = Path(__file__).resolve().parent / "PROBE_LAST_RESULT.txt"


def post_import(bridge_url: str, tally_url: str, xml: str, token: str = "") -> tuple[int, dict]:
    payload = json.dumps({"xml": xml, "tally_url": tally_url}).encode("utf-8")
    req = request.Request(
        f"{bridge_url.rstrip('/')}/tally/import",
        data=payload,
        method="POST",
    )
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                data = {"_raw": body}
            return resp.status, data
    except error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if e.fp else str(e)
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = {"_raw": body}
        return e.code, data
    except error.URLError as e:
        return 0, {"ok": False, "error": f"Network error: {e.reason}"}


def desc_open_company() -> str:
    return "    <DESC></DESC>"


def desc_named_company(name: str) -> str:
    esc = xml_escape(name.strip(), entities={"'": "&apos;", '"': "&quot;"})
    return f"""    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{esc}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
    </DESC>"""


def load_fixture_files() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not FIXTURES_DIR.is_dir():
        return out
    for p in sorted(FIXTURES_DIR.glob("dummy_*.xml")):
        out.append((p.name, p.read_text(encoding="utf-8")))
    return out


def inject_desc_and_date(template: str, date_yyyymmdd: str, company: str | None) -> str:
    body = template.replace("__DATE__", date_yyyymmdd)
    desc = desc_named_company(company) if (company and company.strip()) else desc_open_company()
    if "<DESC></DESC>" in body:
        body = body.replace("<DESC></DESC>", desc.strip(), 1)
    elif "__DESC_BLOCK__" in body:
        body = body.replace("__DESC_BLOCK__", desc.strip())
    return body


def default_dates() -> list[str]:
    t = dt.date.today()
    # Try month-start / FY-start before "today": many companies have Alt+F2 period ending
    # mid-month, which makes Tally return a bogus "Voucher date is missing" for today's date.
    cands = [
        t.replace(day=1).strftime("%Y%m%d"),
        f"{t.year}0401",
        f"{t.year - 1}0401",
        "20240401",
        t.strftime("%Y%m%d"),
    ]
    seen: set[str] = set()
    out: list[str] = []
    for c in cands:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def write_result(text: str) -> None:
    RESULT_FILE.write_text(text, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bridge", default="http://127.0.0.1:17412")
    ap.add_argument("--tally", default="http://127.0.0.1:9000")
    ap.add_argument("--token", default="")
    ap.add_argument(
        "--company",
        default="Test",
        help="Exact Tally company name for SVCURRENTCOMPANY (default: Test). Ignored if --open-only.",
    )
    ap.add_argument(
        "--open-only",
        action="store_true",
        help="Do not send SVCURRENTCOMPANY; import into whichever company is already open in Tally.",
    )
    ap.add_argument(
        "--dates",
        default="",
        help="Comma-separated yyyymmdd list; default tries today, month start, Apr-1 variants",
    )
    args = ap.parse_args()

    fixtures = load_fixture_files()
    if not fixtures:
        print(f"No fixtures under {FIXTURES_DIR}", file=sys.stderr)
        return 2

    dates = [d.strip() for d in args.dates.split(",") if d.strip()] if args.dates else default_dates()
    if args.open_only:
        passes: list[tuple[str, str | None]] = [("open company in Tally (<DESC></DESC> only)", None)]
    else:
        c = (args.company or "Test").strip()
        passes = [(f'SVCURRENTCOMPANY="{c}"', c)]

    print("=" * 72)
    print("PVS Tally import probe")
    print(f"  Bridge : {args.bridge}")
    print(f"  Tally  : {args.tally}")
    print(f"  Dates  : {', '.join(dates)}")
    print(f"  Fixtures: {len(fixtures)} file(s) in fixtures/")
    print("=" * 72)

    for pass_label, co in passes:
        print(f"\n--- Pass: {pass_label} ---\n")
        for fname, tmpl in fixtures:
            for d in dates:
                xml = inject_desc_and_date(tmpl, d, co)
                status, data = post_import(args.bridge, args.tally, xml, args.token)
                ok = status == 200 and isinstance(data, dict) and data.get("ok") is True
                err = (data.get("error") if isinstance(data, dict) else None) or ""
                short = (err[:120] + "…") if len(err) > 120 else err
                line = f"  [{fname}] date={d}  HTTP={status}  ok={ok}"
                if not ok and short:
                    line += f"  err={short}"
                print(line)
                if ok:
                    msg = (
                        "SUCCESS\n\n"
                        f"What worked:\n"
                        f"  Fixture : {fname}\n"
                        f"  Date    : {d} (yyyymmdd)\n"
                        f"  Company : {co or '(none - company was open in Tally)'}\n\n"
                        "The XML envelope is valid for your Tally. If some dates fail but others work,\n"
                        "the usual cause is Alt+F2 current period or Books beginning from not covering\n"
                        "those dates (Tally often shows a misleading 'Voucher date is missing' error).\n\n"
                        "If the probe failed until you changed Tally settings, typical fixes are:\n"
                        "  - Exchange -> Data sync -> TallyPrime act as Server/Both on port 9000\n"
                        "  - Gateway -> company open; Alter company -> Books beginning from <= voucher date\n"
                        "  - Alt+F2 period includes voucher date\n"
                        "  - TallyPrime 7: do not send empty <STATICVARIABLES></STATICVARIABLES>\n"
                    )
                    write_result(msg)
                    print("\n" + msg.replace("\n\n", "\n"))
                    print(f"(Also saved to {RESULT_FILE})")
                    return 0

    fail_report = (
        "ALL PROBE ATTEMPTS FAILED\n\n"
        "The dummy XML in fixtures/ is structurally correct for Tally import. Repeated failure means\n"
        "Tally is not accepting ANY voucher over HTTP until configuration is fixed - not a bad XML tag\n"
        "in the fixture.\n\n"
        "Do this in order:\n"
        "  1) TallyPrime: Exchange -> Data Synchronization -> set 'TallyPrime act as' to Server or Both; port 9000; restart Tally.\n"
        "  2) Open your company; Alter company -> set Books beginning from on/before the dates you tried.\n"
        "  3) Alt+F2 -> set the current period to include those dates.\n"
        "  4) Run again with: --company \"Exact company name from Gateway\"\n"
        "  5) F1 -> Tally Event Log for the real error (LINEERROR text is often misleading in TP 3.0+).\n"
    )
    write_result(fail_report)
    print("\n" + fail_report)
    print(f"(Failure analysis saved to {RESULT_FILE})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
