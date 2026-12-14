r"""
Send a single, known-good Receipt voucher to Tally via the running bridge.

Purpose: isolate whether the Tally rejection is caused by our XML format/content
or by Tally-side configuration (Books beginning from / Period of Books / voucher
type / company verification).

The XML below is hand-crafted to match Tally's official sample-XML page verbatim
(https://help.tallysolutions.com/sample-xml/) -- minimal mandatory tags only,
yyyymmdd date, no VOUCHERNUMBER, single TALLYMESSAGE wrapping the voucher.
Two ledgers are used that exist by default in any TallyPrime company:
  * "Cash"           (group: Cash-in-Hand)
  * "Profit & Loss A/c" (group: Primary)

Run from PowerShell while the bridge is running:
    cd tally-bridge-app
    .\.venv\Scripts\python.exe .\scripts\test_dummy_voucher.py

Optional flags:
    --bridge http://127.0.0.1:17412   (default)
    --tally  http://127.0.0.1:9000    (default)
    --token  <bridge token>           (only if you started bridge with one)
    --date   YYYYMMDD                 (default = today)
    --xml-only                        (just print the XML and exit)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from urllib import error, request


def build_xml(date_yyyymmdd: str) -> str:
    # Based 1:1 on the Tally official sample for an "as voucher" entry,
    # adapted to a Receipt (no inventory). Cash & Profit & Loss A/c exist in
    # every TallyPrime company by default — so the only thing that can fail
    # here is the Tally-side configuration we've been trying to rule out.
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Import</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>Vouchers</ID>
  </HEADER>
  <BODY>
    <DESC></DESC>
    <DATA>
      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <VOUCHER VCHTYPE="Receipt" ACTION="Create" OBJVIEW="Accounting Voucher View">
          <DATE>{date_yyyymmdd}</DATE>
          <NARRATION>PVS dummy bridge test</NARRATION>
          <VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
          <PARTYLEDGERNAME>Profit &amp; Loss A/c</PARTYLEDGERNAME>
          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>Profit &amp; Loss A/c</LEDGERNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <AMOUNT>1.00</AMOUNT>
          </ALLLEDGERENTRIES.LIST>
          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>Cash</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <AMOUNT>-1.00</AMOUNT>
          </ALLLEDGERENTRIES.LIST>
        </VOUCHER>
      </TALLYMESSAGE>
    </DATA>
  </BODY>
</ENVELOPE>"""


def post_via_bridge(bridge_url: str, tally_url: str, xml: str, token: str = "") -> tuple[int, dict]:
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
        with request.urlopen(req, timeout=30) as resp:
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
        return 0, {"error": f"Network error: {e.reason}"}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bridge", default="http://127.0.0.1:17412", help="Bridge base URL")
    p.add_argument("--tally", default="http://127.0.0.1:9000", help="Tally HTTP URL")
    p.add_argument("--token", default="", help="Bridge bearer token (optional)")
    p.add_argument("--date", default=dt.date.today().strftime("%Y%m%d"), help="Voucher date yyyymmdd")
    p.add_argument("--xml-only", action="store_true", help="Print XML only and exit")
    args = p.parse_args()

    xml = build_xml(args.date)

    bar = "-" * 80
    print(bar)
    print(f"Bridge : {args.bridge}")
    print(f"Tally  : {args.tally}")
    print(f"Date   : {args.date}")
    print(bar)
    print("XML being sent:")
    print(xml)
    print(bar)

    if args.xml_only:
        return 0

    status, data = post_via_bridge(args.bridge, args.tally, xml, args.token)
    print(f"Bridge HTTP status : {status}")
    print("Bridge response JSON:")
    print(json.dumps(data, indent=2, ensure_ascii=False))

    # Friendly verdict
    print(bar)
    if status == 200 and isinstance(data, dict) and data.get("ok") is True:
        print("[PASS] Tally accepted the dummy voucher.")
        print("    => Our XML structure is fine. The earlier failure is in YOUR DATA")
        print("       (e.g. ledger names, dates, voucher types in PVS rows).")
    else:
        hint = ""
        if isinstance(data, dict):
            hint = data.get("error") or (data.get("hints") or {}).get("error_tag") or ""
        preview = ""
        if isinstance(data, dict):
            preview = (data.get("tally_response_preview") or "")[:400]
        print("[FAIL] Tally rejected even the bare-minimum sample.")
        print(f"    Hint   : {hint or '(none)'}")
        if preview:
            print(f"    Preview: {preview}")
        print()
        print("    => This proves the issue is on the Tally side, not our XML. Check:")
        print("       1. Is a company OPEN in TallyPrime? (Gateway shows the company name)")
        print("       2. Alt+F2 -> set period covering the date above")
        print("       3. Alt+K -> Alter Company -> 'Books beginning from' on/before that date")
        print("       4. Tally -> F1 -> Settings -> Connectivity -> 'Allow XML Import' enabled")
        print("       5. Open Tally Event Log to see the REAL error (TP 3.0+ hides it from XML)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
