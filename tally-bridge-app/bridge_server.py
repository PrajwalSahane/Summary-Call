"""
Local Tally bridge: browser → this server → Tally HTTP (default port 9000).
Run: python bridge_server.py
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from typing import Optional
from urllib.parse import urlparse

import httpx
from posting_journal import reserve as reserve_posting, finish as finish_posting, lookup as lookup_posting, release_unsent, PostingConflict
from fastapi import Body, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

DEFAULT_BRIDGE_HOST = os.environ.get("TALLY_BRIDGE_HOST", "127.0.0.1")
DEFAULT_BRIDGE_PORT = int(os.environ.get("TALLY_BRIDGE_PORT", "17412"))
DEFAULT_TALLY_URL = os.environ.get("TALLY_SERVER_URL", "http://127.0.0.1:9000").rstrip("/")
BRIDGE_TOKEN = (os.environ.get("TALLY_BRIDGE_TOKEN") or "").strip()
# Opt-in raw XML dump to the bridge console: helps debug which Tally export shape we got.
DEBUG_TALLY = (os.environ.get("TALLY_BRIDGE_DEBUG") or "").strip().lower() in {"1", "true", "yes", "on"}

# Minimal "list companies" style ping — Tally answers when HTTP is enabled
_PING_XML = """<?xml version="1.0" encoding="utf-8"?>
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>List of Companies</ID>
  </HEADER>
  <BODY><DESC></DESC></BODY>
</ENVELOPE>"""

# ---------------------------------------------------------------------------
# Company master export
# ---------------------------------------------------------------------------
# Tally's plain ``Data`` + built-in ``List of Companies`` export returns **only**
# the company Name. To pull other native Company fields (Address, PinCode,
# State, PhoneNumber, BooksFrom, BaseCurrency, IncomeTaxNumber, …) we have to
# redefine the ``List of Companies`` collection in the request and list each
# field as a ``NATIVEMETHOD`` with ``ISINITIALIZE="Yes"``.  This is the same
# trick documented in the Tally developer reference / partner integrations.
#
# GSTIN is NOT a Company field in TallyPrime 3.0+ — it sits on the ``Tax Unit``
# object.  We read it via the TDL formula ``$$CmpGSTaxNumber`` inside a small
# custom report (``_build_company_gstin_report_xml``) scoped to one company.
_LIST_OF_COMPANIES_DATA_XML = """<?xml version="1.0" encoding="utf-8"?>
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Companies</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="List of Companies">
            <TYPE>Company</TYPE>
            <NATIVEMETHOD>Name</NATIVEMETHOD>
            <NATIVEMETHOD>FormalName</NATIVEMETHOD>
            <NATIVEMETHOD>MailingName</NATIVEMETHOD>
            <NATIVEMETHOD>Address</NATIVEMETHOD>
            <NATIVEMETHOD>PinCode</NATIVEMETHOD>
            <NATIVEMETHOD>Email</NATIVEMETHOD>
            <NATIVEMETHOD>PhoneNumber</NATIVEMETHOD>
            <NATIVEMETHOD>MobileNo</NATIVEMETHOD>
            <NATIVEMETHOD>Website</NATIVEMETHOD>
            <NATIVEMETHOD>Fax</NATIVEMETHOD>
            <NATIVEMETHOD>StateName</NATIVEMETHOD>
            <NATIVEMETHOD>CountryName</NATIVEMETHOD>
            <NATIVEMETHOD>IncomeTaxNumber</NATIVEMETHOD>
            <NATIVEMETHOD>PANNumber</NATIVEMETHOD>
            <NATIVEMETHOD>CINNumber</NATIVEMETHOD>
            <NATIVEMETHOD>TANNumber</NATIVEMETHOD>
            <NATIVEMETHOD>StartingFrom</NATIVEMETHOD>
            <NATIVEMETHOD>BooksFrom</NATIVEMETHOD>
            <NATIVEMETHOD>BaseCurrencyName</NATIVEMETHOD>
            <NATIVEMETHOD>BaseCurrencySymbol</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>"""


def _check_token(authorization: Optional[str], x_token: Optional[str]) -> None:
    if not BRIDGE_TOKEN:
        raise HTTPException(503, "Bridge pairing is not configured")
    bearer = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    if bearer == BRIDGE_TOKEN or (x_token and x_token.strip() == BRIDGE_TOKEN):
        return
    raise HTTPException(status_code=401, detail="Invalid or missing bridge token")


# Caller-supplied ``tally_url`` is a forwarding (SSRF) surface. By default only
# loopback targets are permitted; set TALLY_BRIDGE_ALLOW_REMOTE=1 or list hosts
# in TALLY_BRIDGE_ALLOWED_HOSTS to allow a Tally instance on another machine.
_ALLOW_REMOTE_TALLY = (os.environ.get("TALLY_BRIDGE_ALLOW_REMOTE") or "").strip().lower() in {"1", "true", "yes", "on"}
_ALLOWED_TALLY_HOSTS = {
    h.strip().lower()
    for h in (os.environ.get("TALLY_BRIDGE_ALLOWED_HOSTS") or "").split(",")
    if h.strip()
}
# The configured default host is always allowed.
try:
    _default_host = (urlparse(DEFAULT_TALLY_URL).hostname or "").lower()
    if _default_host:
        _ALLOWED_TALLY_HOSTS.add(_default_host)
except ValueError:
    pass


def _resolve_tally_url(candidate: Optional[str]) -> str:
    """Validate and normalize a Tally base URL, blocking non-local SSRF targets."""
    url = (candidate or DEFAULT_TALLY_URL).rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Invalid Tally URL scheme (use http/https)")
    host = (parsed.hostname or "").lower()
    if not host:
        raise HTTPException(status_code=400, detail="Invalid Tally URL host")
    if host in _ALLOWED_TALLY_HOSTS or _ALLOW_REMOTE_TALLY:
        return url
    try:
        if ipaddress.ip_address(host).is_loopback:
            return url
    except ValueError:
        if host == "localhost":
            return url
    raise HTTPException(
        status_code=400,
        detail=(
            "Tally URL host is not allowed. It must be loopback, or set "
            "TALLY_BRIDGE_ALLOW_REMOTE=1 / TALLY_BRIDGE_ALLOWED_HOSTS to permit it."
        ),
    )


def _tally_response_hints(text: str) -> dict:
    t = text or ""
    err = None
    m = re.search(r"<LINEERROR[^>]*>([^<]*)</LINEERROR>", t, re.I)
    if m:
        err = m.group(1).strip() or None  # TallyPrime 3+ may send empty LINEERROR; ignore empty
    if not err:
        m = re.search(r"<FATALERROR[^>]*>([^<]*)</FATALERROR>", t, re.I)
        if m:
            err = m.group(1).strip() or None
    return {"error_tag": err, "length": len(t)}


def _interpret_tally_import_response(
    http_status: int, text: str, import_kind: Optional[str] = None
) -> tuple[bool, str | None, dict]:
    """
    Decide if Tally accepted the import. TallyPrime 3.x may omit meaningful LINEERROR text.
    Uses CREATED / ERRORS tags when present.
    """
    t = (text or "").strip()
    di: dict = {"response_chars": len(t)}
    if not t:
        if http_status == 200:
            return False, "Tally returned no acceptance evidence; check Tally before retrying.", di
        return False, f"Tally returned HTTP {http_status} with an empty body.", di

    tl = t.lower()
    if tl.startswith("<!doctype html") or ("<html" in tl[:200] and "tally" not in tl[:500]):
        return False, "Tally did not return XML (got HTML). Check the Tally HTTP URL/port.", di

    hints = _tally_response_hints(t)

    err_n = None
    m = re.search(r"<ERRORS>\s*(\d+)\s*</ERRORS>", t, re.I)
    if m:
        err_n = int(m.group(1))
        di["errors"] = err_n

    created_n = None
    m = re.search(r"<CREATED>\s*(\d+)\s*</CREATED>", t, re.I)
    if m:
        created_n = int(m.group(1))
        di["created"] = created_n

    altered_n = None
    m = re.search(r"<ALTERED>\s*(\d+)\s*</ALTERED>", t, re.I)
    if m:
        altered_n = int(m.group(1))
        di["altered"] = altered_n

    if http_status != 200 or (err_n is not None and err_n > 0) or hints.get('error_tag'):
        return False, hints.get('error_tag') or f'Tally import incomplete (HTTP {http_status}, errors={err_n}). Check for partial posting.', {**di, **hints}

    # Accept only an explicit successful count; the caller also checks batch completeness.
    if created_n is not None and created_n > 0:
        warn = hints.get("error_tag")
        if warn:
            di["lineerror_warning"] = warn
        return True, None, {**di, **hints}

    if hints.get("error_tag"):
        return False, hints["error_tag"], {**di, **hints}

    if err_n is not None and err_n > 0:
        return False, f"Tally reported ERRORS={err_n} in the import response.", {**di, **hints}

    # LEDGER-only import: Tally often returns CREATED=0, ALTERED=N, no LINEERROR (masters were upserted).
    if import_kind == "masters" and altered_n is not None and altered_n > 0 and not hints.get("error_tag"):
        return True, None, {**di, **hints}

    if created_n is not None and created_n == 0:
        return (
            False,
            "Tally reported CREATED=0 (nothing was imported). "
            "Open the target company in Tally (or set exact name in GodValley Bridge). "
            "TallyPrime 7+: empty STATICVARIABLES can yield 'Could not find Company \"\"' — "
            "avoid empty <STATICVARIABLES></STATICVARIABLES> in custom XML.",
            {**di, **hints},
        )

    if http_status != 200:
        return False, f"Tally HTTP {http_status}: {t[:500]}", {**di, **hints}

    return False, "No explicit Tally acceptance count. Check Tally before retrying.", {**di, **hints}


def _bridge_cors_origins() -> list[str]:
    raw = os.environ.get('TALLY_BRIDGE_ALLOW_ORIGINS') or 'https://godvalley.ai,https://www.godvalley.ai,http://localhost:5173,http://127.0.0.1:5173'
    origins = [value.strip().rstrip('/') for value in raw.split(',') if value.strip()]
    if '*' in origins:
        raise RuntimeError('Bridge origins must be explicit')
    return origins


from contextlib import asynccontextmanager


@asynccontextmanager
async def bridge_lifespan(app):
    from cloud_posting import retry_results
    task=asyncio.create_task(retry_results())
    try:yield
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


app = FastAPI(lifespan=bridge_lifespan,title="GodValley Tally Bridge", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_bridge_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


@app.middleware('http')
async def trusted_origin(request,call_next):
    origin=request.headers.get('origin')
    if origin and origin.rstrip('/') not in _bridge_cors_origins():
        return JSONResponse({'detail':'Origin is not allowed'},status_code=403)
    return await call_next(request)


class EnrollBody(BaseModel):
    origin: str
    token: str = Field(min_length=32,max_length=256)
    name: str = Field(default='Windows bridge',min_length=1,max_length=100)


@app.get('/bridge/identity')
async def bridge_identity(authorization:str|None=Header(None)):
    _check_token(authorization,None)
    from cloud_posting import credentials
    config=credentials()
    return {'bridge_id':config['bridge_id'],'origin':config['origin'],'protocol':2}


@app.post('/bridge/enroll')
async def enroll_bridge(body:EnrollBody,authorization:str|None=Header(None)):
    _check_token(authorization,None)
    from cloud_posting import enroll
    return await enroll(body.origin,body.token,body.name,_bridge_cors_origins())


@app.post('/tally/posting/{token}')
async def post_batch(token:str,authorization:str|None=Header(None)):
    _check_token(authorization,None)
    from uuid import UUID
    try:
        UUID(token)
    except ValueError:
        raise HTTPException(422,'Invalid posting batch') from None
    from cloud_posting import post
    async def execute(xml,url):
        return await _execute_import(ImportBody(xml=xml,tally_url=url,import_kind='vouchers'))
    return await post(token,execute)


class ImportBody(BaseModel):
    xml: str = Field(..., description="Full Tally import XML envelope")
    tally_url: Optional[str] = Field(None, description="Override Tally base URL, e.g. http://127.0.0.1:9000")
    import_kind: Optional[str] = Field(
        None,
        description="Optional: 'masters' treats ALTERED>0 with CREATED=0 as success (ledger upsert batch).",
    )


class PingBody(BaseModel):
    tally_url: Optional[str] = None


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "pvs-tally-bridge",
        "version": "2.0.0",
        "protocol": 2,
        "auth_required": True,
    }


@app.post("/tally/ping")
async def tally_ping(
    body: PingBody = Body(default_factory=PingBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    import time

    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                url,
                content=_PING_XML.encode("utf-8"),
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
    except httpx.ConnectError:
        raise HTTPException(
            status_code=502,
            detail=f"Cannot connect to Tally at {url}. Is Tally running with HTTP enabled on this port?",
        )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Tally did not respond in time.")
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    text = r.text or ""
    hints = _tally_response_hints(text)
    # Best-effort company list extraction so the header pill can say
    # "Connected – 3 companies" right away.
    try:
        company_items = _parse_collection_response(text, "COMPANY")
        companies = [it.get("name", "") for it in company_items if it.get("name")]
    except Exception:
        companies = []
    return {
        "ok": r.status_code == 200,
        "tally_http_status": r.status_code,
        "elapsed_ms": elapsed_ms,
        "tally_url": url,
        "companies": companies,
        "company_count": len(companies),
        "tally_response_preview": text[:1200],
        "hints": hints,
    }


@app.post("/tally/import")
async def tally_import(
    body: ImportBody,
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    _check_token(authorization, x_tally_bridge_token)
    if '<VOUCHER' in body.xml.upper():
        raise HTTPException(403,'Vouchers require an enrolled cloud posting batch')
    return await _execute_import(body)


async def _execute_import(body):
    xml = (body.xml or "").strip()
    if not xml.startswith("<?xml") and not xml.startswith("<ENVELOPE"):
        raise HTTPException(status_code=400, detail="Body.xml must be Tally import XML.")
    url = _resolve_tally_url(body.tally_url)
    try:
        ticket, cached = reserve_posting(xml, url)
        if cached is not None:
            return {**cached, 'replayed': True}
    except (PostingConflict, ET.ParseError) as exc:
        raise HTTPException(409, str(exc)) from exc
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(
                url,
                content=xml.encode("utf-8"),
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
    except httpx.ConnectError:
        release_unsent(ticket)
        return {'ok': False, 'not_sent': True, 'error': 'Cannot connect to Tally. Start Tally with HTTP enabled, then retry.', 'diagnostics': {'created': 0}}
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Tally did not respond in time (import may be large).")
    text = r.text or ""
    hints = _tally_response_hints(text)
    raw_kind = (body.import_kind or "").strip().lower()
    kind = raw_kind if raw_kind in ("masters", "vouchers") else None
    ok, err_msg, diagnostics = _interpret_tally_import_response(r.status_code, text, kind)
    expected = len(ET.fromstring(xml).findall('.//VOUCHER'))
    if expected and diagnostics.get('created', 0) != expected:
        ok, err_msg = False, 'Tally did not confirm every voucher. Check for partial posting before retrying.'
    result = {
        "ok": ok,
        "error": err_msg,
        "tally_http_status": r.status_code,
        "tally_response_preview": text[:8000],
        "hints": hints,
        "diagnostics": diagnostics,
    }
    finish_posting(ticket, result)
    return result


@app.post('/tally/import-status')
async def tally_import_status(body: ImportBody, authorization: Optional[str] = Header(None), x_tally_bridge_token: Optional[str] = Header(None, alias='X-Tally-Bridge-Token')):
    _check_token(authorization, x_tally_bridge_token)
    try:
        result = lookup_posting(body.xml, _resolve_tally_url(body.tally_url))
    except ET.ParseError as exc:
        raise HTTPException(422, 'Invalid XML') from exc
    if result is None:
        raise HTTPException(409, 'No confirmed acceptance is recorded. Inspect the company in Tally; no voucher was resent.')
    return {**result, 'replayed': True}


def _xml_esc(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _build_collection_xml(
    collection_id: str,
    type_name: str,
    fetch_fields: list[str],
    company: Optional[str] = None,
    *,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    extra_static_vars: Optional[list[tuple[str, str]]] = None,
    filter_name: Optional[str] = None,
    filter_formula: Optional[str] = None,
) -> str:
    """Generic Tally TDL collection export request.

    Supports optional date scoping (``SVFROMDATE`` / ``SVTODATE``) for voucher pulls and
    optional ``FILTER`` + ``SYSTEM Formulae`` for per-voucher-type / per-ledger queries.
    """
    sv_lines: list[str] = ["        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"]
    if company:
        sv_lines.append(f"        <SVCURRENTCOMPANY>{_xml_esc(company)}</SVCURRENTCOMPANY>")
    if from_date:
        sv_lines.append(f"        <SVFROMDATE>{_xml_esc(from_date)}</SVFROMDATE>")
    if to_date:
        sv_lines.append(f"        <SVTODATE>{_xml_esc(to_date)}</SVTODATE>")
    for k, v in extra_static_vars or []:
        sv_lines.append(f"        <{k}>{_xml_esc(v)}</{k}>")
    sv_block = "\n".join(sv_lines)

    fetch = ", ".join(fetch_fields)
    filter_tag = ""
    system_tag = ""
    if filter_name and filter_formula:
        filter_tag = f"            <FILTER>{_xml_esc(filter_name)}</FILTER>\n"
        system_tag = (
            f'          <SYSTEM TYPE="Formulae" NAME="{_xml_esc(filter_name)}">'
            f"{filter_formula}</SYSTEM>\n"
        )

    return (
        f'<?xml version="1.0" encoding="utf-8"?>\n'
        f"<ENVELOPE>\n"
        f"  <HEADER>\n"
        f"    <VERSION>1</VERSION>\n"
        f"    <TALLYREQUEST>Export</TALLYREQUEST>\n"
        f"    <TYPE>Collection</TYPE>\n"
        f"    <ID>{_xml_esc(collection_id)}</ID>\n"
        f"  </HEADER>\n"
        f"  <BODY>\n"
        f"    <DESC>\n"
        f"      <STATICVARIABLES>\n"
        f"{sv_block}\n"
        f"      </STATICVARIABLES>\n"
        f"      <TDL>\n"
        f"        <TDLMESSAGE>\n"
        f'          <COLLECTION NAME="{_xml_esc(collection_id)}" ISMODIFY="No">\n'
        f"            <TYPE>{_xml_esc(type_name)}</TYPE>\n"
        f"            <FETCH>{_xml_esc(fetch)}</FETCH>\n"
        f"{filter_tag}"
        f"          </COLLECTION>\n"
        f"{system_tag}"
        f"        </TDLMESSAGE>\n"
        f"      </TDL>\n"
        f"    </DESC>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>\n"
    )


def _as_str(v) -> str:
    """Coerce a parsed XML field to a clean string (it may arrive as list/dict for nested tags)."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, list):
        return _as_str(v[0]) if v else ""
    if isinstance(v, dict):
        return ""
    return str(v).strip()


def _parse_tally_amount(s: str) -> Optional[str]:
    """Normalise Tally's amount strings: ``"1,23,456.78"``, ``"1,234.56 Cr"``, ``"(-)123"``."""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    sign = 1
    if "(-)" in s or s.startswith("-"):
        sign = -1
    numeric = re.sub(r"[^0-9.]", "", s.replace(",", ""))
    if not numeric:
        return None
    try:
        val = Decimal(numeric) * sign
    except InvalidOperation:
        return None
    if "Dr" in s:
        val = abs(val)
    elif "Cr" in s:
        val = -abs(val)
    return format(val, 'f') if val.is_finite() else None


async def _post_to_tally(url: str, xml: str, *, timeout: float = 60.0) -> tuple[int, str]:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(
                url,
                content=xml.encode("utf-8"),
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
    except httpx.ConnectError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Cannot connect to Tally at {url}. Is Tally running with HTTP enabled?",
        ) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Tally did not respond in time.") from exc
    return r.status_code, r.text or ""


def _strip_xml_for_parse(text: str) -> str:
    """Tally sometimes wraps response in BOM / control chars; strip them so ET.fromstring works."""
    s = (text or "").strip()
    if s.startswith("\ufeff"):
        s = s.lstrip("\ufeff")
    s = re.sub(r"&#[0-3]\d?;", "", s)
    return s


def _element_to_dict(node: ET.Element) -> dict:
    """Recursively convert a Tally XML element to a dict.

    Design:
    - Simple text children -> ``record[tag.lower()] = "text"`` (flat, backward compatible).
    - Tags ending in ``.LIST`` or tags that repeat -> ``record[tag.lower()] = [dict, ...]``.
    - Nested element children -> ``record[tag.lower()] = dict`` (recursive).
    - XML attributes preserved as ``_attrs`` when present.
    This lets ledger/stock-item/voucher rows carry their nested GST / entry subtrees
    without breaking existing callers that only read flat string fields.
    """
    record: dict = {}
    if node.attrib:
        record["_attrs"] = {k.lower(): v for k, v in node.attrib.items()}

    by_tag: dict[str, list[ET.Element]] = {}
    for child in node:
        by_tag.setdefault(child.tag, []).append(child)

    for tag, nodes in by_tag.items():
        key = tag.lower()
        is_list_tag = tag.upper().endswith(".LIST")
        values: list = []
        for n in nodes:
            if len(list(n)) > 0:
                values.append(_element_to_dict(n))
            else:
                values.append((n.text or "").strip())
        if is_list_tag or len(nodes) > 1:
            record[key] = values
        else:
            record[key] = values[0]
    return record


def _parse_collection_response(
    text: str, item_tag: str, *, dedup_by_name: bool = True
) -> list[dict]:
    """Parse a Tally collection XML response into a list of flattened-ish dicts.

    Backward-compatible with the earlier flat parser: simple fields remain plain strings
    (``it["parent"]``, ``it["openingbalance"]``...), while nested subtrees come through
    as dicts/lists so stock-item GST details and voucher ledger entries survive.

    When ``dedup_by_name`` is False (used for vouchers where NAME isn't the identity),
    every occurrence is kept.
    """
    s = _strip_xml_for_parse(text)
    if not s:
        return []
    try:
        root = ET.fromstring(s)
    except ET.ParseError:
        return []
    items: list[dict] = []
    seen_names: set[str] = set()
    tag_upper = (item_tag or "").upper()
    for node in root.iter():
        if (node.tag or "").upper() != tag_upper:
            continue
        name = (node.attrib.get("NAME") or node.attrib.get("Name") or "").strip()
        if not name:
            name_el = node.find("NAME")
            if name_el is not None and name_el.text:
                name = name_el.text.strip()
        if dedup_by_name:
            if not name:
                continue
            low = name.lower()
            if low in seen_names:
                continue
            seen_names.add(low)
        record = _element_to_dict(node)
        record.pop("name.list", None)
        record.pop("languagename.list", None)
        if name:
            record["name"] = name
        record.setdefault("name", "")
        items.append(record)
    return items


def _tally_export_to_text(v) -> str:
    """Coerce a value from _element_to_dict (str, nested dict, or list) to one display string.

    Tally often returns simple scalars as plain text, but GST / address / statutory fields
    frequently arrive as nested dicts; the old _as_str(dict) path dropped them to empty."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v).strip()
    if isinstance(v, list):
        parts = [_tally_export_to_text(x) for x in v]
        return ", ".join(p for p in parts if p).strip()
    if isinstance(v, dict):
        for sub in (
            "gstregistrationnumber",
            "gstin",
            "gstno",
            "registrationnumber",
            "statename",
            "state",
            "placeofsupply",
            "name",
            "mailingname",
            "address",
            "pincode",
            "pin",
            "country",
            "countryname",
            "email",
            "phonenumber",
            "mobileno",
            "booksfrom",
            "startingfrom",
            "basecurrencyname",
            "basecurrencysymbol",
            "formalname",
            "incometaxnumber",
        ):
            if sub in v:
                t = _tally_export_to_text(v[sub])
                if t:
                    return t
        for x in v.values():
            t = _tally_export_to_text(x)
            if t and len(t.strip()) >= 2:
                return t
    return ""


def _company_first_text(rec: dict, *keys: str) -> str:
    for k in keys:
        t = _tally_export_to_text(rec.get(k))
        if t:
            return t
    return ""


def _company_gstin_from_lists(rec: dict) -> str:
    for lk in ("gstregistrationdetails.list", "gstregistrationdetails"):
        blob = rec.get(lk)
        if isinstance(blob, list):
            for ent in blob:
                if not isinstance(ent, dict):
                    continue
                for sk in ("gstregistrationnumber", "gstin", "gstno"):
                    t = _tally_export_to_text(ent.get(sk))
                    if t:
                        return t
        if isinstance(blob, dict):
            for sk in ("gstregistrationnumber", "gstin", "gstno"):
                t = _tally_export_to_text(blob.get(sk))
                if t:
                    return t
    return ""


def _company_state_from_lists(rec: dict) -> str:
    for lk in ("gstregistrationdetails.list", "gstregistrationdetails"):
        blob = rec.get(lk)
        if isinstance(blob, list):
            for ent in blob:
                if isinstance(ent, dict):
                    t = _company_first_text(ent, "statename", "placeofsupply", "state")
                    if t:
                        return t
        if isinstance(blob, dict):
            t = _company_first_text(blob, "statename", "placeofsupply", "state")
            if t:
                return t
    return ""


def _address_from_company(rec: dict) -> str:
    addr_blob = rec.get("address.list") or rec.get("address")
    if isinstance(addr_blob, dict):
        parts = [
            _tally_export_to_text(addr_blob.get("mailingname")),
            _tally_export_to_text(addr_blob.get("address")),
            _tally_export_to_text(addr_blob.get("state")),
            _tally_export_to_text(addr_blob.get("country")),
            _tally_export_to_text(addr_blob.get("countryname")),
            _tally_export_to_text(addr_blob.get("pincode")),
        ]
        return ", ".join(p for p in parts if p)
    if isinstance(addr_blob, list):
        parts: list[str] = []
        for a in addr_blob:
            if isinstance(a, dict):
                line = ", ".join(
                    p
                    for p in (
                        _tally_export_to_text(a.get("mailingname")),
                        _tally_export_to_text(a.get("address") or a.get("name")),
                        _tally_export_to_text(a.get("state")),
                        _tally_export_to_text(a.get("country")),
                        _tally_export_to_text(a.get("pincode")),
                    )
                    if p
                )
                if line:
                    parts.append(line)
            elif isinstance(a, str) and a.strip():
                parts.append(a.strip())
        return ", ".join(p for p in parts if p)
    return _tally_export_to_text(addr_blob)


def _company_record_to_metadata_dict(it: dict) -> dict:
    """Build the PVS ``metadata`` object from one Tally ``COMPANY`` XML record (dict)."""
    gstin = _company_first_text(it, "gstregistrationnumber", "gstin") or _company_gstin_from_lists(it)
    state = _company_first_text(it, "statename", "state") or _company_state_from_lists(it)
    formal = _company_first_text(it, "formalname") or _flatten_language_name(it)
    addr_line = _address_from_company(it)
    if not addr_line:
        addr_line = ", ".join(
            p
            for p in (
                _company_first_text(it, "mailingname"),
                _company_first_text(it, "countryname"),
            )
            if p
        )
    pin = _company_first_text(it, "pincode", "pin")
    return {
        "gstin": gstin,
        "state": state,
        "address": addr_line,
        "pincode": pin,
        "email": _company_first_text(it, "email"),
        "phone": _company_first_text(it, "phonenumber", "mobileno"),
        "website": _company_first_text(it, "website"),
        "fax": _company_first_text(it, "fax"),
        "books_from": _company_first_text(it, "booksfrom"),
        "starting_from": _company_first_text(it, "startingfrom"),
        "base_currency": _company_first_text(it, "basecurrencyname"),
        "base_currency_symbol": _company_first_text(it, "basecurrencysymbol"),
        "formal_name": formal,
        "income_tax_number": _company_first_text(it, "incometaxnumber"),
        "pan": _company_first_text(it, "pannumber", "pan"),
        "cin": _company_first_text(it, "cinnumber", "cin"),
        "tan_number": _company_first_text(it, "tannumber", "tan"),
        "country": _company_first_text(it, "countryname", "country"),
    }


def _company_metadata_is_sparse(md: dict) -> bool:
    """True when GSTIN, address, and state are all missing — detail fetch may help."""
    g = (md.get("gstin") or "").strip()
    a = (md.get("address") or "").strip()
    s = (md.get("state") or "").strip()
    return not g and not a and not s


def _company_metadata_needs_detail_fetch(md: dict) -> bool:
    """True when commonly displayed company fields are still missing.

    We keep the old sparse check semantics as a first-level fast path, then trigger
    per-company detail fetch when key fields shown on the Company tab are absent.
    """
    if _company_metadata_is_sparse(md):
        return True
    required_any = (
        "formal_name",
        "gstin",
        "state",
        "address",
        "pincode",
        "email",
        "phone",
        "books_from",
        "starting_from",
        "base_currency",
        "income_tax_number",
        "pan",
        "cin",
        "country",
    )
    for k in required_any:
        if not str(md.get(k) or "").strip():
            return True
    return False


def _build_company_gstin_report_xml(company_name: str) -> str:
    """TDL report that emits GSTIN / state / PAN for one loaded company.

    In TallyPrime 3.0+ GSTIN moved off the Company object and onto the ``Tax Unit``
    object, so a plain Company FETCH will never return it. Instead, Tally exposes
    the current company's active registration via the TDL system formulae
    ``$$CmpGSTaxNumber`` and ``$$CmpGSTState``. We define a tiny report that
    outputs those (plus PAN / CIN) and scope it with ``SVCURRENTCOMPANY``.
    """
    nm = _xml_esc((company_name or "").strip())
    return (
        f'<?xml version="1.0" encoding="utf-8"?>\n'
        f"<ENVELOPE>\n"
        f"  <HEADER>\n"
        f"    <VERSION>1</VERSION>\n"
        f"    <TALLYREQUEST>Export</TALLYREQUEST>\n"
        f"    <TYPE>Data</TYPE>\n"
        f"    <ID>PVSCompanyGSTReport</ID>\n"
        f"  </HEADER>\n"
        f"  <BODY>\n"
        f"    <DESC>\n"
        f"      <STATICVARIABLES>\n"
        f"        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>\n"
        f"        <SVCURRENTCOMPANY>{nm}</SVCURRENTCOMPANY>\n"
        f"      </STATICVARIABLES>\n"
        f"      <TDL>\n"
        f"        <TDLMESSAGE>\n"
        f'          <REPORT NAME="PVSCompanyGSTReport">\n'
        f"            <FORMS>PVSCompanyGSTForm</FORMS>\n"
        f"          </REPORT>\n"
        f'          <FORM NAME="PVSCompanyGSTForm">\n'
        f"            <PARTS>PVSCompanyGSTPart</PARTS>\n"
        f"            <XMLTAG>PVSCOMPANYGST</XMLTAG>\n"
        f"          </FORM>\n"
        f'          <PART NAME="PVSCompanyGSTPart">\n'
        f"            <LINES>PVSCompanyGSTLine</LINES>\n"
        f"            <SCROLLED>Vertical</SCROLLED>\n"
        f"          </PART>\n"
        f'          <LINE NAME="PVSCompanyGSTLine">\n'
        f"            <FIELDS>PVSFldCompanyName, PVSFldGSTIN, PVSFldGSTState,\n"
        f"                    PVSFldPAN, PVSFldCIN, PVSFldIncomeTax</FIELDS>\n"
        f"          </LINE>\n"
        f'          <FIELD NAME="PVSFldCompanyName">\n'
        f"            <SET>##SVCURRENTCOMPANY</SET>\n"
        f"            <XMLTAG>NAME</XMLTAG>\n"
        f"          </FIELD>\n"
        f'          <FIELD NAME="PVSFldGSTIN">\n'
        f"            <SET>$$CmpGSTaxNumber</SET>\n"
        f"            <XMLTAG>GSTIN</XMLTAG>\n"
        f"          </FIELD>\n"
        f'          <FIELD NAME="PVSFldGSTState">\n'
        f"            <SET>$$CmpGSTState</SET>\n"
        f"            <XMLTAG>GSTSTATE</XMLTAG>\n"
        f"          </FIELD>\n"
        f'          <FIELD NAME="PVSFldPAN">\n'
        f"            <SET>$$CmpPANNumber</SET>\n"
        f"            <XMLTAG>PAN</XMLTAG>\n"
        f"          </FIELD>\n"
        f'          <FIELD NAME="PVSFldCIN">\n'
        f"            <SET>$$CmpCINNumber</SET>\n"
        f"            <XMLTAG>CIN</XMLTAG>\n"
        f"          </FIELD>\n"
        f'          <FIELD NAME="PVSFldIncomeTax">\n'
        f"            <SET>$$CmpIncomeTaxNumber</SET>\n"
        f"            <XMLTAG>INCOMETAX</XMLTAG>\n"
        f"          </FIELD>\n"
        f"        </TDLMESSAGE>\n"
        f"      </TDL>\n"
        f"    </DESC>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>\n"
    )


def _build_company_collection_detail_xml(company_name: str) -> str:
    """Secondary detail fetch — register a ``Company`` collection scoped to one company
    via ``SVCURRENTCOMPANY`` and FETCH common master fields. Used when the Object export
    doesn't return usable rows on a given Tally build."""
    nm = _xml_esc((company_name or "").strip())
    fetch = (
        "NAME, FORMALNAME, MAILINGNAME, GSTREGISTRATIONNUMBER, STATENAME, COUNTRYNAME, "
        "ADDRESS, PINCODE, EMAIL, PHONENUMBER, MOBILENO, BOOKSFROM, STARTINGFROM, "
        "BASECURRENCYNAME, BASECURRENCYSYMBOL, INCOMETAXNUMBER, CINNUMBER, PANNUMBER, "
        "TANNUMBER, WEBSITE, FAX"
    )
    return (
        f'<?xml version="1.0" encoding="utf-8"?>\n'
        f"<ENVELOPE>\n"
        f"  <HEADER>\n"
        f"    <VERSION>1</VERSION>\n"
        f"    <TALLYREQUEST>Export</TALLYREQUEST>\n"
        f"    <TYPE>Collection</TYPE>\n"
        f"    <ID>PVSCompanyMasterDetail</ID>\n"
        f"  </HEADER>\n"
        f"  <BODY>\n"
        f"    <DESC>\n"
        f"      <STATICVARIABLES>\n"
        f"        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>\n"
        f"        <SVCURRENTCOMPANY>{nm}</SVCURRENTCOMPANY>\n"
        f"      </STATICVARIABLES>\n"
        f"      <TDL>\n"
        f"        <TDLMESSAGE>\n"
        f'          <COLLECTION NAME="PVSCompanyMasterDetail" ISMODIFY="No">\n'
        f"            <TYPE>Company</TYPE>\n"
        f"            <FETCH>{fetch}</FETCH>\n"
        f"          </COLLECTION>\n"
        f"        </TDLMESSAGE>\n"
        f"      </TDL>\n"
        f"    </DESC>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>\n"
    )


def _build_company_master_object_xml(company_name: str) -> str:
    """Canonical Tally export for one Company master: ``TYPE=Object``, ``SUBTYPE=Company``,
    ``ID TYPE=\"Name\"``, plus a ``FETCHLIST`` of fields. Reliably returns GST / address / FY / etc.
    when the company is loaded in Tally."""
    nm = _xml_esc((company_name or "").strip())
    fetch_tags = [
        "NAME", "FORMALNAME", "MAILINGNAME",
        "GSTREGISTRATIONNUMBER", "STATENAME", "COUNTRYNAME",
        "ADDRESS", "PINCODE", "EMAIL", "PHONENUMBER", "MOBILENO",
        "BOOKSFROM", "STARTINGFROM",
        "BASECURRENCYNAME", "BASECURRENCYSYMBOL",
        "INCOMETAXNUMBER", "CINNUMBER", "PANNUMBER", "TANNUMBER",
        "WEBSITE", "FAX",
    ]
    fetch_block = "\n".join(f"        <FETCH>{t}</FETCH>" for t in fetch_tags)
    return (
        f'<?xml version="1.0" encoding="utf-8"?>\n'
        f"<ENVELOPE>\n"
        f"  <HEADER>\n"
        f"    <VERSION>1</VERSION>\n"
        f"    <TALLYREQUEST>Export</TALLYREQUEST>\n"
        f"    <TYPE>Object</TYPE>\n"
        f"    <SUBTYPE>Company</SUBTYPE>\n"
        f'    <ID TYPE="Name">{nm}</ID>\n'
        f"  </HEADER>\n"
        f"  <BODY>\n"
        f"    <DESC>\n"
        f"      <STATICVARIABLES>\n"
        f"        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>\n"
        f"        <SVCURRENTCOMPANY>{nm}</SVCURRENTCOMPANY>\n"
        f"      </STATICVARIABLES>\n"
        f"      <FETCHLIST>\n"
        f"{fetch_block}\n"
        f"      </FETCHLIST>\n"
        f"    </DESC>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>\n"
    )


def _flatten_language_name(rec: dict) -> str:
    """Some Tally collections put the display name only under LANGUAGENAME.LIST > NAME.LIST > NAME.
    Returns a best-effort string name from that nested blob."""
    blob = rec.get("languagename.list") or rec.get("name.list")
    if isinstance(blob, list) and blob:
        blob = blob[0]
    if isinstance(blob, dict):
        inner = blob.get("name.list") or blob.get("name")
        if isinstance(inner, list) and inner:
            inner = inner[0]
        if isinstance(inner, dict):
            n = inner.get("name")
            if isinstance(n, list) and n:
                n = n[0]
            return str(n or "").strip()
        if isinstance(inner, str):
            return inner.strip()
    return ""


class TallyMastersBody(BaseModel):
    tally_url: Optional[str] = None
    company: Optional[str] = Field(
        None,
        description="Optional Tally company name for ledger/group/voucher-type fetches; "
        "uses the open company when omitted.",
    )


async def _tally_company_gstin_details(url: str, company_name: str) -> dict:
    """Run the GSTIN/PAN TDL report for one company and return a dict of the useful fields."""
    try:
        xml = _build_company_gstin_report_xml(company_name)
        st, text = await _post_to_tally(url, xml, timeout=30.0)
        if DEBUG_TALLY:
            preview = (text or "")[:600].replace("\n", " ")
            print(
                f"[GodValley Tally Bridge] company-gst-report {company_name!r} "
                f"status={st} len={len(text or '')} preview={preview}"
            )
        if st != 200 or not (text or "").strip():
            return {}
        root = ET.fromstring(_strip_xml_for_parse(text))
    except Exception as exc:
        if DEBUG_TALLY:
            print(f"[GodValley Tally Bridge] company-gst-report exception for {company_name!r}: {exc}")
        return {}

    def _first(tag: str) -> str:
        el = root.find(f".//{tag}")
        return (el.text or "").strip() if el is not None and el.text else ""

    out: dict = {}
    gst = _first("GSTIN")
    if gst:
        out["gstin"] = gst
    state = _first("GSTSTATE")
    if state:
        out["state"] = state
    pan = _first("PAN")
    if pan:
        out["pan"] = pan
    cin = _first("CIN")
    if cin:
        out["cin"] = cin
    inctax = _first("INCOMETAX")
    if inctax:
        out["income_tax_number"] = inctax
    return out


async def _tally_company_detail_once(
    url: str, company_name: str, xml: str, *, label: str
) -> Optional[dict]:
    """Run one detail-fetch XML against Tally and extract a metadata dict for ``company_name``."""
    st, text = await _post_to_tally(url, xml, timeout=45.0)
    if DEBUG_TALLY:
        preview = (text or "")[:800].replace("\n", " ")
        print(
            f"[GodValley Tally Bridge] company-detail[{label}] {company_name!r} "
            f"status={st} len={len(text or '')} preview={preview}"
        )
    if st != 200 or not (text or "").strip():
        return None

    rows = _parse_collection_response(text, "COMPANY", dedup_by_name=False)
    want = (company_name or "").strip().lower()
    chosen: Optional[dict] = None
    for r in rows:
        if str(r.get("name") or "").strip().lower() == want:
            chosen = r
            break
    if chosen is None and rows:
        chosen = rows[0]

    # Some TallyPrime builds don't wrap results in a <COMPANY> element at all; they emit
    # the FETCH fields directly under BODY/DATA. Fall back to parsing the envelope itself.
    if chosen is None:
        try:
            root = ET.fromstring(_strip_xml_for_parse(text))
            flat = _element_to_dict(root)
            # Walk down BODY/DATA/... to flatten any nested envelope wrappers into one dict.
            merged: dict = {}

            def _collect(d: dict) -> None:
                for k, v in d.items():
                    if isinstance(v, dict):
                        _collect(v)
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, dict):
                                _collect(item)
                            elif isinstance(item, str) and item:
                                merged.setdefault(k, item)
                    elif isinstance(v, str) and v:
                        merged.setdefault(k, v)

            _collect(flat)
            if merged:
                chosen = merged
        except Exception:
            chosen = None

    if not chosen:
        return None
    md = _company_record_to_metadata_dict(chosen)
    if DEBUG_TALLY:
        print(f"[GodValley Tally Bridge] company-detail[{label}] {company_name!r} parsed={md}")
    return md


async def _tally_company_detail_metadata(url: str, company_name: str) -> Optional[dict]:
    """Second-stage fetch: full Company master fields.

    Tries multiple XML shapes because Tally's behaviour for company metadata varies
    across TallyPrime releases:
      1. ``TYPE=Object`` + ``SUBTYPE=Company`` + ``ID TYPE="Name"`` (canonical).
      2. ``TYPE=Collection`` with a TDL-registered ``Company`` collection scoped by
         ``SVCURRENTCOMPANY`` (works on older Tally.ERP9 / some Prime builds).

    Returns the first sufficiently-complete result, otherwise any result, otherwise ``None``.
    """
    attempts = (
        (_build_company_master_object_xml(company_name), "object"),
        (_build_company_collection_detail_xml(company_name), "collection"),
    )
    best: Optional[dict] = None
    for xml, label in attempts:
        try:
            md = await _tally_company_detail_once(url, company_name, xml, label=label)
        except Exception as exc:
            if DEBUG_TALLY:
                print(f"[GodValley Tally Bridge] company-detail[{label}] exception: {exc}")
            md = None
        if not md:
            continue
        if not _company_metadata_needs_detail_fetch(md):
            return md
        if best is None:
            best = md
    return best


@app.post("/tally/companies/debug")
async def tally_companies_debug(
    body: TallyMastersBody = Body(default_factory=TallyMastersBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """Diagnostic endpoint: fire every company XML shape we know about against Tally
    and return the **raw** response text + parsed shape side-by-side. Paste the JSON
    back into the PR when Tally returns empty / partial data so we can lock in the
    exact request that works on this build.
    """
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)

    async def _run(label: str, xml: str) -> dict:
        try:
            st, text = await _post_to_tally(url, xml, timeout=60.0)
        except HTTPException as exc:
            return {"label": label, "error": exc.detail, "status": 0, "length": 0, "raw": ""}
        except Exception as exc:  # noqa: BLE001
            return {"label": label, "error": str(exc), "status": 0, "length": 0, "raw": ""}
        raw = (text or "")[:4000]
        parsed = _parse_collection_response(text, "COMPANY", dedup_by_name=False)
        parsed_preview: list[dict] = []
        for row in parsed[:3]:
            flat: dict = {}
            for k, v in row.items():
                if isinstance(v, (dict, list)):
                    flat[k] = v if isinstance(v, dict) else v[:3]
                else:
                    flat[k] = v
            parsed_preview.append(flat)
        return {
            "label": label,
            "status": st,
            "length": len(text or ""),
            "parsed_count": len(parsed),
            "parsed_preview": parsed_preview,
            "raw": raw,
        }

    results = [await _run("list-of-companies-native", _LIST_OF_COMPANIES_DATA_XML)]

    # list-of-companies-fetch (the older FETCH-based shape we used as fallback).
    fb_xml = _build_collection_xml(
        "List of Companies",
        "Company",
        [
            "NAME", "FORMALNAME", "MAILINGNAME", "ADDRESS", "PINCODE",
            "EMAIL", "PHONENUMBER", "MOBILENO", "STATENAME", "COUNTRYNAME",
            "INCOMETAXNUMBER", "PANNUMBER", "CINNUMBER",
            "BOOKSFROM", "STARTINGFROM",
            "BASECURRENCYNAME", "BASECURRENCYSYMBOL",
        ],
    )
    results.append(await _run("list-of-companies-fetch", fb_xml))

    # Per-company detail shapes — run them only for the first company we saw.
    first_name: str = ""
    for r in results:
        for row in r.get("parsed_preview") or []:
            nm = (row.get("name") or "").strip() if isinstance(row, dict) else ""
            if nm:
                first_name = nm
                break
        if first_name:
            break

    if first_name:
        results.append(await _run("gstin-report", _build_company_gstin_report_xml(first_name)))
        results.append(await _run("company-object", _build_company_master_object_xml(first_name)))
        results.append(await _run("company-collection-detail", _build_company_collection_detail_xml(first_name)))

    return {"ok": True, "tally_url": url, "first_company": first_name, "results": results}


@app.post("/tally/companies")
async def tally_companies(
    body: TallyMastersBody = Body(default_factory=TallyMastersBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """List every company loaded in the Tally instance the bridge can reach,
    with GSTIN / state / address / FY / base currency when available."""
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    # 1) Redefined ``List of Companies`` collection with NATIVEMETHOD fields.
    status, text = await _post_to_tally(url, _LIST_OF_COMPANIES_DATA_XML, timeout=60.0)
    print(f"[GodValley Tally Bridge] /tally/companies native-list status={status} len={len(text or '')}")
    if DEBUG_TALLY:
        preview = (text or "")[:800].replace("\n", " ")
        print(f"[GodValley Tally Bridge]   preview={preview}")
    items = _parse_collection_response(text, "COMPANY")
    # Some builds return no ``COMPANY`` nodes from (1); fall back so we never sync an
    # empty list to PVS (that used to wipe the firm cache when replace=true).
    if not items:
        fb_xml = _build_collection_xml(
            "List of Companies",
            "Company",
            [
                "NAME",
                "GSTREGISTRATIONNUMBER",
                "STATENAME",
                "ADDRESS",
                "PINCODE",
                "EMAIL",
                "PHONENUMBER",
                "MOBILENO",
                "BOOKSFROM",
                "STARTINGFROM",
                "BASECURRENCYNAME",
                "BASECURRENCYSYMBOL",
                "FORMALNAME",
                "INCOMETAXNUMBER",
                "COUNTRYNAME",
                "MAILINGNAME",
            ],
        )
        st2, text2 = await _post_to_tally(url, fb_xml, timeout=60.0)
        if st2 == 200 and (text2 or "").strip():
            items = _parse_collection_response(text2, "COMPANY")
            status, text = st2, text2
    if not items:
        st3, text3 = await _post_to_tally(url, _PING_XML, timeout=30.0)
        if st3 == 200 and (text3 or "").strip():
            items = _parse_collection_response(text3, "COMPANY")
            status, text = st3, text3

    out: list[dict] = []
    for it in items:
        nm = (it.get("name") or "").strip()
        if not nm:
            continue
        out.append({"name": nm, "parent": "", "metadata": _company_record_to_metadata_dict(it)})

    # 2) Always pull GSTIN / PAN / CIN / IncomeTaxNumber via the TDL report —
    #    these no longer live on the Company object in TallyPrime 3.0+.
    #    Also re-fetch the native Company master for any row still missing
    #    address / state after step (1).
    if out:
        sem = asyncio.Semaphore(3)

        async def _enrich(row: dict) -> None:
            base = dict(row.get("metadata") or {})

            async with sem:
                gst_extra = await _tally_company_gstin_details(url, row["name"])
            for k, v in (gst_extra or {}).items():
                if v and not (str(base.get(k) or "").strip()):
                    base[k] = v

            # Fall back to the heavier per-company master fetch when key company
            # fields are still missing after the native-method pull + GST report.
            if _company_metadata_needs_detail_fetch(base):
                async with sem:
                    extra = await _tally_company_detail_metadata(url, row["name"])
                if extra:
                    for k, v in extra.items():
                        if v and not (str(base.get(k) or "").strip()):
                            base[k] = v

            row["metadata"] = base

        await asyncio.gather(*(_enrich(r) for r in out))

    return {
        "ok": status == 200,
        "tally_http_status": status,
        "items": out,
        "count": len(out),
    }


@app.post("/tally/ledgers")
async def tally_ledgers(
    body: TallyMastersBody = Body(default_factory=TallyMastersBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """List every ledger in the chosen Tally company (CA-defined names land here too)."""
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    # Bank ledgers in Tally carry account-no / IFSC under <BANKDETAILS> (and the legacy
    # ACCOUNTNUMBER fields). We fetch those too so the app can auto-pick the right
    # bank ledger for a statement based on its account_no.
    xml = _build_collection_xml(
        "List of Ledgers",
        "Ledger",
        [
            "NAME",
            "PARENT",
            "OPENINGBALANCE",
            "CLOSINGBALANCE",
            "ISDEEMEDPOSITIVE",
            "ISBILLWISEON",
            "PARTYGSTIN",
            "GSTREGISTRATIONTYPE",
            "LEDSTATENAME",
            "LEDGERPHONE",
            "LEDGERMOBILE",
            "EMAIL",
            "LEDGERCONTACT",
            "INCOMETAXNUMBER",
            "BANKDETAILS",
            "BANKACCOUNTNUMBER",
            "ACCOUNTNUMBER",
            "BANKIFSCODE",
            "IFSCODE",
            "BANKNAME",
        ],
        company=(body.company or None),
    )
    status, text = await _post_to_tally(url, xml)
    items = _parse_collection_response(text, "LEDGER")

    def _digits_only(s: str) -> str:
        return re.sub(r"\D", "", s or "")

    out_items = []
    for it in items:
        acct = (
            _as_str(it.get("bankaccountnumber"))
            or _as_str(it.get("accountnumber"))
            or _as_str(it.get("bankdetails"))
        )
        ifsc = _as_str(it.get("bankifscode")) or _as_str(it.get("ifscode"))
        bank_name = _as_str(it.get("bankname"))
        acct_digits = _digits_only(acct)
        opening_raw = _as_str(it.get("openingbalance"))
        closing_raw = _as_str(it.get("closingbalance"))
        out_items.append(
            {
                "name": it["name"],
                "parent": _as_str(it.get("parent")),
                "opening_balance": opening_raw,
                "metadata": {
                    "account_no": acct,
                    "account_digits": acct_digits,
                    "ifsc": ifsc,
                    "bank_name": bank_name,
                    "gstin": _as_str(it.get("partygstin")),
                    "gst_registration_type": _as_str(it.get("gstregistrationtype")),
                    "state": _as_str(it.get("ledstatename")),
                    "phone": _as_str(it.get("ledgerphone")) or _as_str(it.get("ledgermobile")),
                    "email": _as_str(it.get("email")),
                    "contact": _as_str(it.get("ledgercontact")),
                    "income_tax_number": _as_str(it.get("incometaxnumber")),
                    "is_deemed_positive": _as_str(it.get("isdeemedpositive")),
                    "is_billwise_on": _as_str(it.get("isbillwiseon")),
                    "opening_balance_raw": opening_raw,
                    "opening_balance": _parse_tally_amount(opening_raw),
                    "closing_balance_raw": closing_raw,
                    "closing_balance": _parse_tally_amount(closing_raw),
                },
            }
        )
    return {
        "ok": status == 200,
        "tally_http_status": status,
        "items": out_items,
        "count": len(out_items),
    }


@app.post("/tally/groups")
async def tally_groups(
    body: TallyMastersBody = Body(default_factory=TallyMastersBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """List every group (so we can pick a valid PARENT when auto-creating a ledger)."""
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    xml = _build_collection_xml(
        "List of Groups",
        "Group",
        ["NAME", "PARENT", "ISBILLWISEON", "ISSUBLEDGER", "ISREVENUE", "AFFECTSGROSSPROFIT"],
        company=(body.company or None),
    )
    status, text = await _post_to_tally(url, xml)
    items = _parse_collection_response(text, "GROUP")
    out = []
    for it in items:
        out.append(
            {
                "name": it["name"],
                "parent": _as_str(it.get("parent")),
                "metadata": {
                    "is_billwise_on": _as_str(it.get("isbillwiseon")),
                    "is_subledger": _as_str(it.get("issubledger")),
                    "is_revenue": _as_str(it.get("isrevenue")),
                    "affects_gross_profit": _as_str(it.get("affectsgrossprofit")),
                },
            }
        )
    return {
        "ok": status == 200,
        "tally_http_status": status,
        "items": out,
        "count": len(out),
    }


@app.post("/tally/voucher-types")
async def tally_voucher_types(
    body: TallyMastersBody = Body(default_factory=TallyMastersBody),
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """List voucher types (default + CA-customised) so VchType dropdowns mirror Tally exactly.

    Exposes ``is_deemed_positive``, ``affects_stock``, numbering method and common-narration
    flag so the app can decide per type whether to send stock-allocations / Dr-Cr direction.
    """
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    xml = _build_collection_xml(
        "List of Voucher Types",
        "VoucherType",
        [
            "NAME",
            "PARENT",
            "ISDEEMEDPOSITIVE",
            "AFFECTSSTOCK",
            "NUMBERINGMETHOD",
            "USECOMMONNARRATION",
            "ISOPTIONAL",
            "ISACTIVE",
        ],
        company=(body.company or None),
    )
    status, text = await _post_to_tally(url, xml)
    items = _parse_collection_response(text, "VOUCHERTYPE")
    out = []
    for it in items:
        out.append(
            {
                "name": it["name"],
                "parent": _as_str(it.get("parent")),
                "metadata": {
                    "is_deemed_positive": _as_str(it.get("isdeemedpositive")),
                    "affects_stock": _as_str(it.get("affectsstock")),
                    "numbering_method": _as_str(it.get("numberingmethod")),
                    "use_common_narration": _as_str(it.get("usecommonnarration")),
                    "is_optional": _as_str(it.get("isoptional")),
                    "is_active": _as_str(it.get("isactive")),
                },
            }
        )
    return {
        "ok": status == 200,
        "tally_http_status": status,
        "items": out,
        "count": len(out),
    }


# ── Stock / Inventory / Cost Centre masters ───────────────────────────────────


# ── Last voucher number (for next-number suggestion at push time) ────────────


class LastVoucherNumberBody(BaseModel):
    tally_url: Optional[str] = None
    company: Optional[str] = None
    voucher_type: str = Field(..., description="Exact Tally voucher type name, e.g. 'Payment'")
    from_date: Optional[str] = Field(None, description="Optional 'D-MMM-YYYY' lower bound")
    to_date: Optional[str] = Field(None, description="Optional 'D-MMM-YYYY' upper bound")


@app.post("/tally/last-voucher-number")
async def tally_last_voucher_number(
    body: LastVoucherNumberBody,
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """Max VOUCHERNUMBER for a given voucher type (optionally date-scoped).
    Used to suggest the next number when pushing."""
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    vtype = (body.voucher_type or "").strip()
    if not vtype:
        raise HTTPException(status_code=400, detail="voucher_type is required")
    xml = _build_collection_xml(
        "PVS Last Voucher",
        "Voucher",
        ["VOUCHERNUMBER", "VOUCHERTYPENAME", "DATE"],
        company=(body.company or None),
        from_date=body.from_date,
        to_date=body.to_date,
        filter_name="PvsVchType",
        filter_formula=f'$VoucherTypeName = "{_xml_esc(vtype)}"',
    )
    status, text = await _post_to_tally(url, xml, timeout=60.0)
    items = _parse_collection_response(text, "VOUCHER", dedup_by_name=False)

    max_num: Optional[int] = None
    last_raw = ""
    last_date = ""
    for it in items:
        raw = _as_str(it.get("vouchernumber"))
        if not raw:
            continue
        digits = re.sub(r"\D", "", raw)
        try:
            n = int(digits) if digits else None
        except ValueError:
            n = None
        if n is not None and (max_num is None or n > max_num):
            max_num = n
            last_raw = raw
            last_date = _as_str(it.get("date"))
    next_num = (max_num + 1) if max_num is not None else 1
    return {
        "ok": status == 200,
        "tally_http_status": status,
        "voucher_type": vtype,
        "last_voucher_number": last_raw,
        "last_voucher_number_int": max_num,
        "last_voucher_date": last_date,
        "suggested_next": next_num,
        "count": len(items),
    }


# ── Day-book / voucher pull ───────────────────────────────────────────────────


class TallyLedgerBalanceBody(BaseModel):
    tally_url: Optional[str] = None
    company: Optional[str] = None
    ledger: str = Field(..., description="Exact Tally ledger name to fetch the balance for")
    as_of: Optional[str] = Field(
        None,
        description="Optional 'D-MMM-YYYY' (e.g. '1-Apr-2026'); when set, scopes the fetch via SVTODATE.",
    )


@app.post("/tally/ledger-balance")
async def tally_ledger_balance(
    body: TallyLedgerBalanceBody,
    authorization: Optional[str] = Header(None),
    x_tally_bridge_token: Optional[str] = Header(None, alias="X-Tally-Bridge-Token"),
):
    """Closing balance for a single ledger (so the app can compare statement opening
    against the Tally bank-ledger balance before a push)."""
    _check_token(authorization, x_tally_bridge_token)
    url = _resolve_tally_url(body.tally_url)
    ledger = (body.ledger or "").strip()
    if not ledger:
        raise HTTPException(status_code=400, detail="ledger is required")

    sv_lines = []
    if body.company:
        sv_lines.append(f"        <SVCURRENTCOMPANY>{_xml_esc(body.company)}</SVCURRENTCOMPANY>")
    if body.as_of:
        sv_lines.append(f"        <SVTODATE>{_xml_esc(body.as_of)}</SVTODATE>")
    sv_block = "\n".join(sv_lines)

    # FILTER on $Name = ledger keeps Tally from returning the entire ledger collection.
    xml = (
        f'<?xml version="1.0" encoding="utf-8"?>\n'
        f"<ENVELOPE>\n"
        f"  <HEADER>\n"
        f"    <VERSION>1</VERSION>\n"
        f"    <TALLYREQUEST>Export</TALLYREQUEST>\n"
        f"    <TYPE>Collection</TYPE>\n"
        f"    <ID>PVS Ledger Balance</ID>\n"
        f"  </HEADER>\n"
        f"  <BODY>\n"
        f"    <DESC>\n"
        f"      <STATICVARIABLES>\n"
        f"        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>\n"
        f"{sv_block}\n"
        f"      </STATICVARIABLES>\n"
        f"      <TDL>\n"
        f"        <TDLMESSAGE>\n"
        f'          <COLLECTION NAME="PVS Ledger Balance" ISMODIFY="No">\n'
        f"            <TYPE>Ledger</TYPE>\n"
        f"            <FETCH>NAME, OPENINGBALANCE, CLOSINGBALANCE</FETCH>\n"
        f"            <FILTER>PvsName</FILTER>\n"
        f"          </COLLECTION>\n"
        f'          <SYSTEM TYPE="Formulae" NAME="PvsName">$Name = "{_xml_esc(ledger)}"</SYSTEM>\n'
        f"        </TDLMESSAGE>\n"
        f"      </TDL>\n"
        f"    </DESC>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>\n"
    )
    status, text = await _post_to_tally(url, xml)
    items = _parse_collection_response(text, "LEDGER")
    item = next((it for it in items if it.get("name", "").lower() == ledger.lower()), None)
    closing_str = (item or {}).get("closingbalance", "") if item else ""
    opening_str = (item or {}).get("openingbalance", "") if item else ""
    return {
        "ok": status == 200 and item is not None,
        "tally_http_status": status,
        "found": item is not None,
        "ledger": (item or {}).get("name", ledger),
        "opening_balance_raw": opening_str,
        "opening_balance": _parse_tally_amount(opening_str),
        "closing_balance_raw": closing_str,
        "closing_balance": _parse_tally_amount(closing_str),
    }


def main():
    import uvicorn
    global BRIDGE_TOKEN
    if not ipaddress.ip_address(DEFAULT_BRIDGE_HOST).is_loopback:
        raise RuntimeError('Bridge must bind to loopback')
    if not BRIDGE_TOKEN:
        from app_settings import load_settings
        BRIDGE_TOKEN = load_settings().bridge_token

    print(f"[GodValley Tally Bridge] http://{DEFAULT_BRIDGE_HOST}:{DEFAULT_BRIDGE_PORT}")
    print(f"[GodValley Tally Bridge] → Tally default {DEFAULT_TALLY_URL}")
    print("[GodValley Tally Bridge] build=2026-04-21 company-native-methods+gst-report")
    if DEBUG_TALLY:
        print("[GodValley Tally Bridge] Debug XML logging ENABLED (TALLY_BRIDGE_DEBUG=1)")
    if BRIDGE_TOKEN:
        print("[GodValley Tally Bridge] Token auth ENABLED")
    uvicorn.run(app, host=DEFAULT_BRIDGE_HOST, port=DEFAULT_BRIDGE_PORT, reload=False)


if __name__ == "__main__":
    main()
