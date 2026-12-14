"""
Bank Statement App — FastAPI Backend
Includes all API routes for auth, companies, statements, transactions, tally, and AI extraction.
"""
from accounting import auth_work
from contextlib import asynccontextmanager
from decimal import Decimal
from pydantic_core import to_jsonable_python
from fastapi import UploadFile, HTTPException, File, Form, Query, Header, BackgroundTasks, Body, Request
from fastapi import FastAPI
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, StringConstraints, ValidationError, field_validator, model_validator
from email.headerregistry import Address
from typing import Annotated, List, Literal, Optional
from AI.pdf_transaction_highlight import find_highlight_rects_normalized
from date_norm import year_month_key_from_tx_date
from accounting import bank_review
from accounting.bank_api import BankFields, ExactMoney, create_router as bank_review_router
import asyncio
import os
import json
import db as database
from accounting import entitlements, processing, storage, identity
from accounting.client_ip import client_ip
import billing_service
import security
import hmac
from security_headers import RequestSizeMiddleware, SecurityHeadersMiddleware
import uuid
from accounting.imports import ImportProblem
from accounting.bank_extraction import _VALID_VOUCHER_TYPES
from accounting.tally_xml import MasterXmlBody, build_master_xml
from Database.supabasedb import _get_pool as accounting_pool
from settings import get_settings
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token


GOOGLE_CLIENT_ID = get_settings().GOOGLE_CLIENT_ID.strip()


def _parse_json_field(val) -> dict:
    if val is None:
        return {}
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return {}
    return {}


def _transactions_with_sl_no(txns: list) -> list:
    """1-based row index in stable DB order (matches ORDER BY id)."""
    return [{**t, "sl_no": i} for i, t in enumerate(txns, start=1)]


def _statement_status_payload(row: dict) -> dict:
    """Shape for polling / upload response (single statement)."""
    if not row:
        return {}
    sid = row["id"]
    status = row.get("status") or "processing"
    file_name = row.get("file_name") or ""
    base = {"id": sid, "status": status, "total": row.get("total", 0), "file": file_name}
    raw = _parse_json_field(row.get("raw_json"))
    vr = _parse_json_field(row.get("validation_report_json"))
    if status == "failed":
        base["error"] = vr.get("error") or "Processing failed"
        base["validation"] = vr
        return base
    if status == "processing":
        base["error"] = None
        base["job_progress"] = int(row.get("job_progress") or 0)
        base["job_stage"] = (row.get("job_stage") or "") or "Processing…"
        return base
    base["error"] = None
    base["validation"] = vr
    base["extracted_fields"] = {k: v for k, v in raw.items() if k != "statement"}
    # Surface the duplicate-of pointer so the Upload UI can warn (see Statements.jsx polling).
    if row.get("duplicate_of"):
        base["duplicate_of"] = int(row["duplicate_of"])
    return base


# ── Lifespan (replaces on_event("startup")) ───────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    security._secret()  # Fail before opening the database if production signing is misconfigured.
    from AI.openrouter import configure_logging as configure_openrouter_logging
    configure_openrouter_logging()
    from accounting.storage import initialize as initialize_storage
    initialize_storage()
    from accounting.operations import validate_deployment
    validate_deployment()
    config = get_settings()
    print(f"[DB] Backend: PostgreSQL (Supabase). Pool per process: min={config.DB_POOL_MIN} max={config.DB_POOL_MAX}.")
    tasks=[]
    leader=None
    pool=None
    try:
        await database.init_db()
        pool=await accounting_pool()
        leader=await pool.acquire()
        if not await leader.fetchval('SELECT pg_try_advisory_lock(734193024)'):
            raise RuntimeError('Another application instance is active; replicas are unsupported')
        app.state.checkpoint_guard=True
        from accounting.durable_jobs import worker as process_worker
        tasks=[asyncio.create_task(billing_service.worker()),asyncio.create_task(process_worker(pool))]
        try:
            yield
        finally:
            app.state.checkpoint_guard=False
            for task in tasks:task.cancel()
            results=await asyncio.gather(*tasks,return_exceptions=True)
            for result in results:
                if isinstance(result,Exception):raise result
    finally:
        if leader:
            await leader.execute('SELECT pg_advisory_unlock(734193024)')
            await pool.release(leader)
        await database.close_pool()


def api_documentation(production: bool):
    """Interactive API docs stay off in production."""
    if production:
        return {'docs_url': None, 'redoc_url': None, 'openapi_url': None}
    return {'docs_url': '/docs', 'redoc_url': '/redoc', 'openapi_url': '/openapi.json'}


# ── App setup ─────────────────────────────────────────────────────────────────
_production = get_settings().production
app = FastAPI(title="GodValley Accounting API", version="1.0.0", lifespan=lifespan, **api_documentation(_production))


@app.middleware('http')
async def backup_checkpoint_guard(request,call_next):
    if request.method not in ('GET','HEAD','OPTIONS') and request.url.path.startswith('/api/'):
        # Enabled after lifespan initializes the schema; isolated API tests omit lifespan.
        if getattr(app.state,'checkpoint_guard',False):
            async with (await accounting_pool()).acquire() as conn:
                if await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):
                    return JSONResponse({'detail':'Maintenance checkpoint in progress; retry shortly'},status_code=503,headers={'Retry-After':'30'})
    return await call_next(request)


_cors_allow = get_settings().cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_allow,
    allow_credentials=_cors_allow != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestSizeMiddleware, upload_limit=processing.MAX_REQUEST_BYTES + 4 * 1024 * 1024)


class BasePathMiddleware:
    """Serve the app under APP_BASE_PATH when the proxy keeps that prefix."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.asgi_app(scope, receive, send)
        routed = get_settings().route_path(scope.get('path') or '/')
        if routed is None:
            return await JSONResponse({'detail': 'Not found'}, status_code=404)(scope, receive, send)
        if routed != scope.get('path'):
            scope = dict(scope)
            scope['path'] = routed
            scope['raw_path'] = routed.encode()
        return await self.asgi_app(scope, receive, send)


app.add_middleware(BasePathMiddleware)


@app.exception_handler(ImportProblem)
async def invalid_import(request, exc):
    return JSONResponse(status_code=422, content={'detail': str(exc)})

DOCS_DIR = get_settings().DOCS_DIR

_FRONTEND_DIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Frontend", "dist")


def _resolve_statement_pdf_disk_path(file_name: str) -> Optional[str]:
    """Absolute path to a statement PDF under ``DOCS_DIR``, or ``None`` if invalid / missing."""
    fn = (file_name or "").strip()
    if not fn.lower().endswith(".pdf"):
        return None
    if "/" in fn or "\\" in fn or ".." in fn:
        return None
    safe = os.path.basename(fn)
    path = os.path.normpath(os.path.join(DOCS_DIR, safe))
    docs_root = os.path.realpath(DOCS_DIR)
    try:
        real_pdf = os.path.realpath(path)
        common = os.path.commonpath([real_pdf, docs_root])
    except (OSError, ValueError):
        return None
    if common != docs_root:
        return None
    if not os.path.isfile(path):
        return None
    return path


# ── Pydantic request models ────────────────────────────────────────────────────

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
LastName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
FirmName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
InviteCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class SignupFields(BaseModel):
    first_name: Name
    last_name: LastName = ""
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    mobile: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] = ""
    firm_name: FirmName | None = None
    invite_code: InviteCode | None = None

    @field_validator('email')
    @classmethod
    def valid_email(cls, value):
        try:
            address = Address(addr_spec=value)
            if not address.username or not address.domain or any(char.isspace() for char in value):
                raise ValueError()
        except ValueError:
            raise ValueError('Enter a valid email address') from None
        return value

    @model_validator(mode='after')
    def choose_firm(self):
        if bool(self.firm_name) == bool(self.invite_code):
            raise ValueError('Provide exactly one of firm_name or invite_code')
        return self


class RegisterRequest(SignupFields):
    password: str | None = Field(default=None, min_length=12, max_length=128)

class LoginRequest(BaseModel):
    email: str
    password: str = Field(max_length=1024)


class RefreshRequest(BaseModel):
    refresh_token: str


class GoogleAuthRequest(BaseModel):
    id_token: str
    firm_name: FirmName | None = None
    invite_code: InviteCode | None = None
    first_name: Name | None = None
    last_name: LastName | None = None

    @model_validator(mode='after')
    def one_firm_option(self):
        if self.firm_name and self.invite_code:
            raise ValueError('Provide exactly one of firm_name or invite_code')
        return self


class UserPatch(BaseModel):
    is_active: Optional[Literal[0, 1]] = None
    role: Optional[Literal['admin', 'tax_professional']] = None


class BillingCheckoutRequest(BaseModel):
    plan_code: Optional[str] = None
    addon: Optional[str] = None

class CompanyRequest(BaseModel):
    name: str
    code: str = ""
    gst: str = ""
    address: str = ""
    tally_company_name: str = ""


class TallyCompanyBindRequest(BaseModel):
    """Pick a Tally company on the Upload page → backend ensures a matching PVS row."""
    tally_company_name: str

class TransactionUpdate(BankFields):
    revision: int = Field(ge=1)


class TransactionCreateRequest(BaseModel):
    """Submit manual values together; omitted values retain the legacy blank-row API."""

    after_tx_id: Optional[int] = Field(default=None, gt=0)
    values: Optional[BankFields] = None
    verify: Literal[False] = False
    request_key: Optional[uuid.UUID] = None


class HighlightRectsRequest(BaseModel):
    """Locate drawn text for this transaction on one PDF page (searchable PDFs)."""

    pdf_page: int = Field(..., ge=1, description="1-based PDF page number")
    narration: str = ""
    tx_date: Optional[str] = None
    amount: Optional[float] = None

class BulkUpdateRequest(BankFields):
    tx_ids: List[int] = Field(min_length=1, max_length=100)
    revisions: dict[int, int] = Field(min_length=1, max_length=100)

class StatementRevalidateRequest(BaseModel):
    expected_review_revision: int | None = Field(default=None,ge=1)
    bank_name: Optional[str] = None
    account_no: Optional[str] = None
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    opening_balance: ExactMoney | None = Field(default=None, max_digits=18, decimal_places=2)
    closing_balance: ExactMoney | None = Field(default=None, max_digits=18, decimal_places=2)
    total_debits: ExactMoney | None = Field(default=None, max_digits=18, decimal_places=2)
    total_credits: ExactMoney | None = Field(default=None, max_digits=18, decimal_places=2)
    transaction_count: int | None = Field(default=None, strict=True, ge=0, le=1000000000)
    count_change_reason: str | None = Field(default=None, max_length=500)
    summary_change_reason: str | None = Field(default=None,max_length=1000)

class TallySyncRequest(BaseModel):
    statement_id: int
    # Optional {tx_id (str/int): remote_id (str)} mapping written to transactions.tally_remote_id.
    # Used by the new idempotent-push pipeline so the server records the GUID we sent to Tally.
    remote_ids: Optional[dict] = None


# ── Pydantic models — Ledger Import ───────────────────────────────────────────

class LedgerRow(BaseModel):
    ledger_name: str
    parent_group: str = ""


class EntityLedgerRequest(BaseModel):
    company_id: int = Field(gt=0)
    entity_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    ledger_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class TallyMasterItem(BaseModel):
    name: str
    parent: str = ""
    metadata: dict = Field(default_factory=dict)


class TallyMastersSyncRequest(BaseModel):
    """Frontend posts what the local bridge fetched from Tally; we cache it per firm."""

    master_type: str   # 'company' | 'ledger' | 'group' | 'voucher_type'
    tally_company: str = ""   # exact Tally company name; "" for the company list itself
    items: List[TallyMasterItem] = Field(default_factory=list)
    replace: bool = True   # default REPLACE so deletes in Tally are reflected on next sync


class TallyConnectReportRequest(BaseModel):
    """Real connection telemetry recorded after the browser pinged the local bridge."""

    bridge_url: Optional[str] = None
    tally_url: Optional[str] = None
    last_ping_ms: Optional[int] = None
    companies_seen: int = 0
    connected: bool = False


class TallyPrefsPatch(BaseModel):
    active_tally_company: Optional[str] = None
    tally_auto_sync_minutes: Optional[int] = None


class ThemePreferenceRequest(BaseModel):
    theme: str

# ── Root / health ─────────────────────────────────────────────────────────────

@app.get('/api/ready')
async def api_ready():
    from accounting.operations import readiness
    return await readiness(await accounting_pool())


@app.get("/api/health")
async def api_health():
    return {"ok": True}


@app.get("/")
async def root():
    index_html = os.path.join(_FRONTEND_DIST, "index.html")
    if os.path.isfile(index_html):
        return FileResponse(index_html)
    return {"status": "GodValley Accounting API running"}


# ── Auth ──────────────────────────────────────────────────────────────────────

async def _limit_upload(user_id: int):
    """Bound statement uploads per signed-in user. Login and recovery use _limit_auth."""
    key = hmac.new(security._secret().encode(), f'upload:{user_id}'.encode(), 'sha256').hexdigest()
    if await database.consume_auth_attempt(key, 3600) > 60:
        raise HTTPException(429, 'Too many statement uploads. Please wait and try again.', headers={'Retry-After': '3600'})


async def _limit_auth(request: Request, account: str | None = None):
    client = client_ip(request)
    limits = [('ip:' + client, 120 if request.url.path.endswith('/refresh') else 60, 60)]
    if account:
        limits.append(('account:' + account.strip().casefold(), 10, 300))
    for attempt_identity, maximum, window in limits:
        key = hmac.new(security._secret().encode(), (request.url.path + ':' + attempt_identity).encode(), 'sha256').hexdigest()
        if await database.consume_auth_attempt(key, window) > maximum:
            raise HTTPException(429, 'Too many sign-in attempts. Please wait and try again.', headers={'Retry-After': str(window)})

async def _build_login_response(user: dict, email: str) -> dict:
    firm = await database.get_firm(user["firm_id"]) if user.get("firm_id") else None
    token, refresh_token = await identity.issue_session(await accounting_pool(), user)
    return {
        "token": token,
        "_refresh": refresh_token,
        "user": {
            "id": user["id"],
            "name": f"{user['first_name']} {user['last_name']}".strip(),
            "first_name": user['first_name'],
            "last_name": user['last_name'],
            "email": user["email"],
            "role": user["role"],
            "firm_id": user.get("firm_id"),
            "firm_name": firm["name"] if firm else None,

            "theme_preference": user.get("theme_preference") or "light",
        },
    }


def _check_user_active(user: dict) -> None:
    if isinstance(user, dict) and user.get("error") == "suspended":
        raise HTTPException(status_code=403, detail="Your account has been suspended. Contact your admin.")
    if user.get("is_active", 1) == 0:
        raise HTTPException(status_code=403, detail="Your account has been suspended. Contact your admin.")


@app.post("/api/auth/register")
async def register(req: RegisterRequest, request: Request):
    await _limit_auth(request, req.email)
    if req.password is not None:
        identity.password_check(req.password)
    return JSONResponse(status_code=202, content=await identity.request_registration(await accounting_pool(),req.model_dump()))


@app.post("/api/auth/login")
async def login(req: LoginRequest, request: Request):
    await _limit_auth(request, req.email)
    user = await database.get_user_by_email(req.email, req.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    _check_user_active(user)
    if not user.get('email_verified_at'):
        return JSONResponse(await identity.recovery_session(await accounting_pool(),user),status_code=202)
    return identity.response(await _build_login_response(user, req.email))


async def _verify_google(token):
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(503,'Google Sign-In is not configured')
    try:
        claims = await auth_work.run(google_id_token.verify_oauth2_token,token,google_requests.Request(),GOOGLE_CLIENT_ID)
    except ValueError:
        raise HTTPException(401,'Invalid or expired Google token') from None
    if not claims.get('sub') or not claims.get('email') or claims.get('email_verified') is not True:
        raise HTTPException(400,'Google email is not verified')
    return claims


@app.post("/api/auth/google")
async def google_auth(req: GoogleAuthRequest, request: Request):
    await _limit_auth(request)
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="Google Sign-In is not configured on this server. Set GOOGLE_CLIENT_ID.",
        )

    idinfo = await _verify_google(req.id_token)
    google_sub, email = idinfo['sub'], idinfo['email'].strip().lower()

    user = await database.get_user_by_google_sub(google_sub)
    if not user:
        user = await database.get_user_by_email_only(email)
        if user:
            _check_user_active(user)
            if user.get("google_sub") not in (None, "", google_sub):
                raise HTTPException(status_code=401, detail="Sign in with the Google account already linked to this user.")
        if user and not user.get("google_sub"):
            raise HTTPException(409, detail={'code': 'account_link_required',
                'message': 'Sign in with your password and verify your email before explicitly linking Google.'})

    if user:
        _check_user_active(user)
        if user.get('identity_conflict') or user.get('deleted_at'):
            raise HTTPException(409,'Account requires operator recovery')
        if identity.email_key(user['email']) != email:
            raise HTTPException(409,'Google email changed; use verified account recovery')
        async with (await accounting_pool()).acquire() as conn:
            await conn.execute('UPDATE users SET email_verified_at=NOW() WHERE id=$1',user['id'])
        user['email_verified_at'] = 'verified'
        return identity.response(await _build_login_response(user, email))

    if not req.firm_name and not req.invite_code:
        raise HTTPException(
            status_code=400,
            detail="New Google account. Provide firm_name (to create a firm) or invite_code (to join one).",
        )

    firm_id = None
    role = "tax_professional"

    if req.firm_name:
        role = "admin"
    else:
        # Consume only inside the same transaction that creates the membership.
        role = 'tax_professional'

    token_name = (idinfo.get("name") or "").strip()
    first_name = (req.first_name or idinfo.get("given_name") or "").strip()
    last_name = (req.last_name or idinfo.get("family_name") or "").strip()
    if not first_name and token_name:
        parts = token_name.split(None, 1)
        first_name = parts[0]
        last_name = last_name or (parts[1] if len(parts) > 1 else "")
    if not first_name:
        first_name = email.split("@", 1)[0] or "User"

    try:
        signup = SignupFields(first_name=first_name, last_name=last_name, email=email,
                              firm_name=req.firm_name, invite_code=req.invite_code)
    except ValidationError as exc:
        raise HTTPException(422, detail=exc.errors(include_context=False, include_input=False)) from None
    async with (await accounting_pool()).acquire() as conn, conn.transaction(), entitlements.bound(conn):
        if signup.invite_code:
            invitation = await identity.consume_invitation(conn,signup.invite_code,email)
            firm_id = invitation['firm_id']
        result = await database.create_user(signup.first_name,signup.last_name,signup.email,'','',role,firm_id,
            google_sub=google_sub,new_firm_name=signup.firm_name,email_verified=True)
        if result.get('error'):
            raise HTTPException(409,result['error'])

    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])

    user = await database.get_user_by_google_sub(google_sub)
    if not user:
        raise HTTPException(status_code=500, detail="Account created but could not be loaded")

    payload = await _build_login_response(user, email)
    if req.firm_name:
        payload["message"] = f"Firm '{req.firm_name.strip()}' created!"

    else:
        payload["message"] = "Joined firm successfully!"
    return identity.response(payload,status=201)


@app.post("/api/auth/refresh")
async def refresh_token(request: Request):
    await _limit_auth(request)
    identity.check_origin(request)
    token, raw, remaining = await identity.rotate_session(await accounting_pool(),request.cookies.get(identity.COOKIE,''))
    return identity.response({'token':token,'_refresh':raw},max_age=remaining)


@app.put("/api/auth/theme")
async def update_theme_preference(
    req: ThemePreferenceRequest,
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    user_id = info.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    if req.theme not in ("light", "dark"):
        raise HTTPException(status_code=400, detail="Invalid theme. Use 'light' or 'dark'.")
    result = await database.set_user_theme_preference(user_id, req.theme)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return JSONResponse(content=result)


# ── Admin — User Management (firm-scoped) ─────────────────────────────────────

async def _get_caller_info(authorization: Optional[str]) -> dict:
    """Verify the signed session token, return caller's user_id and firm_id."""
    token = security.extract_bearer(authorization)
    claims = security.decode_access_token(token) if token else None
    if not claims:
        return {"user_id": None, "firm_id": None}
    user_id = claims["user_id"]
    user = await database.get_user_by_id(user_id)
    if not security.session_matches(claims, user) or not await identity.session_valid(await accounting_pool(),claims):
        return {"user_id": None, "firm_id": None}
    return {"user_id": user_id, "firm_id": user.get('firm_id')}




def _require_firm(info: dict) -> int:
    """Common 401/400 guard used by every firm-scoped endpoint."""
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    firm_id = info.get("firm_id")
    if firm_id is None:
        raise HTTPException(
            status_code=400,
            detail="No firm associated with this user. Register through the standard flow "
            "or set users.firm_id in the database to a valid firms.id.",
        )
    return int(firm_id)


async def _require_company_owned(info: dict, company_id: int) -> int:
    firm_id = _require_firm(info)
    owner = await database.company_firm_id(company_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Company not found")
    if owner != firm_id:
        raise HTTPException(status_code=403, detail="This company belongs to another firm")
    return firm_id


async def _require_statement_owned(info: dict, stmt_id: int) -> int:
    firm_id = _require_firm(info)
    owner = await database.statement_firm_id(stmt_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Statement not found")
    if owner != firm_id:
        raise HTTPException(status_code=403, detail="This statement belongs to another firm")
    return firm_id




async def _require_firm_admin(info: dict) -> tuple[int, dict]:
    """Firm-scoped admin guard for billing checkout and portal."""
    firm_id = _require_firm(info)
    user = await database.get_user_by_id(info["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only firm admins can manage billing")
    return firm_id, user


async def _require_same_firm_target(info: dict, target_user_id: int) -> tuple[int, dict]:
    """Admin-only guard for managing another user in the caller's own firm."""
    firm_id, _admin = await _require_firm_admin(info)
    target = await database.get_user_by_id(target_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target.get("firm_id") != firm_id:
        raise HTTPException(status_code=403, detail="This user belongs to another firm")
    return firm_id, target


@app.get("/api/users")
async def list_users(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    users = await database.list_users(firm_id=firm_id)
    return JSONResponse(content=users)


@app.patch("/api/users/{user_id}")
async def update_user(user_id: int, patch: UserPatch, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    _firm_id, _target = await _require_same_firm_target(info, user_id)
    if user_id == info['user_id'] and patch.role == 'tax_professional':
        raise HTTPException(400, 'Another admin must change your role')
    if patch.is_active is not None:
        if user_id == info["user_id"] and patch.is_active == 0:
            raise HTTPException(status_code=400, detail="You cannot suspend your own account")
    try:
        await database.update_user_access(user_id, role=patch.role, is_active=patch.is_active)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(content={"ok": True})


@app.delete("/api/users/{user_id}")
async def remove_user(user_id: int, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    if user_id == info.get("user_id"):
        raise HTTPException(status_code=400, detail="You cannot delete your own account")
    await _require_same_firm_target(info, user_id)
    try:
        await database.delete_user(user_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(content={"ok": True})


# ── Companies ─────────────────────────────────────────────────────────────────

@app.get("/api/companies")
async def get_companies(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user. Log out and register (or join with an invite code), "
            "or set users.firm_id in the database to a valid firms.id.",
        )
    companies = await database.list_companies(firm_id=info["firm_id"])
    return JSONResponse(content=companies)


@app.post("/api/companies")
async def create_company(req: CompanyRequest, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user. Log out and register (or join with an invite code), "
            "or set users.firm_id in the database to a valid firms.id.",
        )
    raise HTTPException(
        status_code=403,
        detail="Manual company creation is disabled. Pull company from Tally and use the Tally selection flow.",
    )


@app.post("/api/companies/from-tally")
async def create_company_from_tally(
    req: TallyCompanyBindRequest,
    authorization: Optional[str] = Header(None),
):
    """Idempotent — picks an existing PVS company by tally_company_name (or display name)
    and stamps the Tally binding, otherwise creates a fresh one. Eliminates the
    "register the company twice" complaint that motivated the masters-sync feature."""
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    result = await database.find_or_create_company_by_tally(firm_id, req.tally_company_name)
    if isinstance(result, dict) and "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    status = 201 if result.get("created") else 200
    return JSONResponse(status_code=status, content=result)


@app.delete("/api/companies/{company_id}")
async def remove_company(company_id: int, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, company_id)
    try:
        await database.delete_company(company_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    from accounting.extraction_diagnostics import delete_company
    await asyncio.to_thread(delete_company, company_id)
    return JSONResponse(content={"message": "Company deleted"})


# ── Statements ────────────────────────────────────────────────────────────────

@app.get("/api/statements")
async def get_statements(
    company_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: Optional[str] = Query(None),
    company: Optional[str] = Query(None),
    bank: Optional[str] = Query(None),
    account: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    period_from: Optional[str] = Query(None),
    period_to: Optional[str] = Query(None),
    completed_from: Optional[str] = Query(None),
    completed_to: Optional[str] = Query(None),
    tx_min: Optional[int] = Query(None, ge=0),
    tx_max: Optional[int] = Query(None, ge=0),
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    payload = await database.list_statements(
        company_id=company_id,
        firm_id=firm_id,
        page=page,
        page_size=page_size,
        search=search,
        company=company,
        bank=bank,
        account=account,
        status=status,
        period_from=period_from,
        period_to=period_to,
        completed_from=completed_from,
        completed_to=completed_to,
        tx_min=tx_min,
        tx_max=tx_max,
    )
    return JSONResponse(content=payload)


@app.get("/api/statements/{stmt_id}")
async def get_statement(stmt_id: int, authorization: Optional[str] = Header(None)):
    """Single statement header + company fields (avoids loading the full firm list on Review/Analytics)."""
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user. Log out and register (or join with an invite code), "
            "or set users.firm_id in the database to a valid firms.id.",
        )
    row = await database.get_statement_by_id_with_company(stmt_id, info["firm_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    row['validation_report_json'] = compact_report(row.get('validation_report_json'))
    return JSONResponse(content=row)


def compact_report(value):
    report = _parse_json_field(value)
    def bounded(item):
        if isinstance(item, dict):
            result = {key: bounded(val) for key,val in item.items() if key not in ('transactions','rows','issues','source_activities','source_rows','posting_blockers')}
            if isinstance(item.get('source_activities'),list):
                result.update(source_activities_count=len(item['source_activities']),source_activities=bounded(item['source_activities'][:25]))
            return result
        if isinstance(item, list):
            return [bounded(val) for val in item[:100]]
        return item
    return bounded(report)


async def _start_bank_batch(company_id, bank_name, files, authorization, request_key, background_tasks=None, pdf_password=''):
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, company_id)
    await _limit_upload(info['user_id'])
    contents, size, pages = await processing.read_files(files, pdf_password)
    if any(os.path.splitext(name)[1].lower() not in ('.pdf', '.xlsx', '.xls', '.csv') for name, _ in contents):
        raise HTTPException(422, 'Unsupported bank statement format')
    try:
        await asyncio.to_thread(storage.ensure_capacity, DOCS_DIR, size)
    except storage.StorageUnavailable as exc:
        raise HTTPException(503, detail={'code': 'storage_unavailable', 'message': str(exc)}) from None
    pool = await accounting_pool()
    job, fresh = await entitlements.admit(pool, _require_firm(info), info['user_id'], company_id,
        request_key, processing.source_fingerprint(contents, [company_id, bank_name]), 'bank', pages, size)
    if not fresh:
        return JSONResponse(status_code=200 if job['state'] == 'complete' else 202, content=entitlements.public_job(job))
    from accounting.durable_jobs import enqueue
    job = await enqueue(pool,job,contents,bank_name,pdf_password)
    return JSONResponse(status_code=202,content=entitlements.public_job(job))


@app.post('/api/statements/upload')
async def upload_statement(company_id: int = Query(...), bank_name: str = Query(''), files: list[UploadFile] = File(...),
                           authorization: Optional[str] = Header(None), idempotency_key: Optional[str] = Header(None),
                           pdf_password: str = Form('')):
    return await _start_bank_batch(company_id, bank_name, files, authorization, idempotency_key, pdf_password=pdf_password)


@app.post('/api/statements/upload-async')
async def upload_statement_async(background_tasks: BackgroundTasks, company_id: int = Query(...), bank_name: str = Query(''),
                                 files: list[UploadFile] = File(...), authorization: Optional[str] = Header(None),
                                 idempotency_key: Optional[str] = Header(None), pdf_password: str = Form('')):
    return await _start_bank_batch(company_id, bank_name, files, authorization, idempotency_key, background_tasks, pdf_password)


@app.get("/api/statements/{stmt_id}/processing-status")
async def statement_processing_status(
    stmt_id: int,
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user. Log out and register (or join with an invite code), "
            "or set users.firm_id in the database to a valid firms.id.",
        )
    row = await database.get_statement_processing_status_for_firm(stmt_id, info["firm_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    return JSONResponse(content=_statement_status_payload(row))


@app.delete("/api/statements/{stmt_id}")
async def remove_statement(stmt_id: int, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, stmt_id)
    try:
        await database.delete_statement(stmt_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return JSONResponse(content={"message": "Statement deleted"})


@app.get("/api/statements/{stmt_id}/summary")
async def statement_summary(stmt_id: int, authorization: Optional[str] = Header(None)):
    """Compute analytics summary for a statement (category totals, monthly data, top payees)."""
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, stmt_id)
    txns = await database.get_transactions(stmt_id)
    if not txns:
        return JSONResponse(content={"total_in": 0, "total_out": 0, "net": 0, "count": 0})

    total_in  = sum(Decimal(str(t["amount"] or 0)) for t in txns if (bank_review.transaction_direction(t) == 'Deposit'))
    total_out = sum(Decimal(str(t["amount"] or 0)) for t in txns if not (bank_review.transaction_direction(t) == 'Deposit'))

    # Monthly
    from collections import defaultdict
    month_map = defaultdict(lambda: {"in": 0, "out": 0})
    for t in txns:
        m = year_month_key_from_tx_date(t.get("tx_date"))
        if not m:
            continue
        if (bank_review.transaction_direction(t) == 'Deposit'):
            month_map[m]["in"] += Decimal(str(t["amount"] or 0))
        else:
            month_map[m]["out"] += Decimal(str(t["amount"] or 0))
    monthly = [{"month": k, **v, "net": v["in"]-v["out"]} for k, v in sorted(month_map.items())]

    # Top payees (money-out rows)
    payee_map = defaultdict(Decimal)
    for t in txns:
        if not (bank_review.transaction_direction(t) == 'Deposit') and t.get("narration"):
            payee_map[t["narration"][:30].strip()] += Decimal(str(t["amount"] or 0))
    top_payees = sorted(payee_map.items(), key=lambda x: -x[1])[:10]

    return JSONResponse(content=to_jsonable_python({
        "total_in": total_in,
        "total_out": total_out,
        "net": total_in - total_out,
        "count": len(txns),
        "monthly": monthly,
        "top_payees": [{"name": k, "amount": v} for k, v in top_payees],
    }))


# ── Transactions ──────────────────────────────────────────────────────────────

@app.get("/api/statements/{stmt_id}/pdf")
async def get_statement_pdf(stmt_id: int, authorization: Optional[str] = Header(None)):
    """Original statement PDF for review (firm-scoped)."""
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user.",
        )
    row = await database.get_statement_by_id_for_firm(stmt_id, info["firm_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    fn = (row.get("file_name") or "").strip()
    path = _resolve_statement_pdf_disk_path(fn)
    if not path:
        raise HTTPException(status_code=404, detail="PDF file not found on server")
    safe = os.path.basename(fn)
    return FileResponse(path, media_type="application/pdf", filename=safe)


@app.get("/api/statements/{stmt_id}/odl-layout")
async def get_statement_odl_layout(stmt_id: int, authorization: Optional[str] = Header(None)):
    """
    OpenDataLoader JSON layout for this statement (when library extraction ran).
    Omitted from statement list payloads for size; fetch here when needed for UI / bbox work.
    """
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(status_code=403, detail="No firm linked to this user.")
    row = await database.get_statement_by_id_for_firm(stmt_id, info["firm_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    raw = row.get("odl_layout_json")
    if not raw:
        return JSONResponse(content={"layout": None})
    if isinstance(raw, dict):
        return JSONResponse(content={"layout": raw})
    if isinstance(raw, str):
        try:
            return JSONResponse(content={"layout": json.loads(raw)})
        except json.JSONDecodeError:
            return JSONResponse(content={"layout": None, "error": "Stored layout is not valid JSON"})
    return JSONResponse(content={"layout": None})


@app.post("/api/statements/{stmt_id}/highlight-rects")
async def post_statement_highlight_rects(
    stmt_id: int,
    body: HighlightRectsRequest,
    authorization: Optional[str] = Header(None),
):
    """
    PyMuPDF text search on the saved PDF — normalized rectangles (0..1) to highlight
    the transaction row in a canvas/pdf.js viewer. Empty when the page has no matching text
    (e.g. pure image scan).
    """
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(status_code=403, detail="No firm linked to this user.")
    row = await database.get_statement_by_id_for_firm(stmt_id, info["firm_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    path = _resolve_statement_pdf_disk_path((row.get("file_name") or "").strip())
    if not path:
        raise HTTPException(status_code=404, detail="PDF file not found on server")
    rects = find_highlight_rects_normalized(
        path,
        body.pdf_page,
        body.narration,
        body.tx_date,
        body.amount,
    )
    return JSONResponse(content={"rects": rects, "source": "text_search"})


@app.get("/api/statements/{stmt_id}/transactions")
async def get_txns(stmt_id: int, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, stmt_id)
    raise HTTPException(410,'Use the revision-bound bank-review pages or the statement CSV export')


@app.post("/api/statements/{stmt_id}/transactions")
async def create_txn(
    stmt_id: int,
    req: TransactionCreateRequest = Body(default_factory=TransactionCreateRequest),
    authorization: Optional[str] = Header(None),
    idempotency_key: Optional[str] = Header(None),
):
    """Atomically save a pending manual transaction when extraction missed a line."""
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, stmt_id)
    request_key = str(req.request_key) if req.request_key else idempotency_key
    entitlements.key(request_key)
    try:
        row = await database.insert_manual_transaction(
            stmt_id, after_tx_id=req.after_tx_id,
            values=req.values.model_dump(exclude_unset=True, mode='json') if req.values is not None else None,
            user_id=info['user_id'], expected_firm_id=_require_firm(info),
            request_key=request_key,
        )
    except entitlements.IdempotencyConflict as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not row:
        raise HTTPException(status_code=404, detail="Statement not found")
    return JSONResponse(content=row)


async def _apply_bank_change(info, revisions, patch=None, *, delete=False):
    try:
        return await bank_review.mutate(await accounting_pool(), _require_firm(info),
            info['user_id'], revisions, patch, delete=delete)
    except bank_review.ValidationConflict as exc:
        raise HTTPException(409, exc.detail) from exc
    except bank_review.ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/transactions/{tx_id}")
async def update_txn(tx_id: int, req: TransactionUpdate, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    return await _apply_bank_change(info, {tx_id: req.revision},
        req.model_dump(exclude={'revision'}, exclude_unset=True, mode='json'))


@app.delete("/api/transactions/{tx_id}")
async def delete_txn(tx_id: int, revision: int = Query(..., ge=1), authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    return await _apply_bank_change(info, {tx_id: revision}, delete=True)


@app.post("/api/transactions/bulk-update")
async def bulk_update_txns(req: BulkUpdateRequest, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    if set(req.tx_ids) != set(req.revisions):
        raise HTTPException(422, 'Supply the current revision for every selected entry')
    return await _apply_bank_change(info, req.revisions,
        req.model_dump(exclude={'tx_ids', 'revisions'}, exclude_unset=True, mode='json'))


@app.post("/api/statements/{stmt_id}/revalidate")
async def revalidate_statement(
    stmt_id: int,
    req: StatementRevalidateRequest,
    authorization: Optional[str] = Header(None),
):
    """Apply CA edits to statement summary fields and re-run math validation."""
    info = await _get_caller_info(authorization)
    if info.get("user_id") is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if info.get("firm_id") is None:
        raise HTTPException(
            status_code=403,
            detail="No firm linked to this user. Log out and register (or join with an invite code), "
            "or set users.firm_id in the database to a valid firms.id.",
        )

    stmt = await database.get_statement_by_id_for_firm(stmt_id, info["firm_id"])
    if not stmt:
        raise HTTPException(status_code=404, detail="Statement not found")

    if req.expected_review_revision is not None and req.expected_review_revision != stmt.get('review_revision'):
        raise HTTPException(409,'Statement review changed. Reload before saving summary changes.')

    txns = await database.get_transactions(stmt_id)
    if not txns:
        raise HTTPException(status_code=400, detail="No transactions found for this statement")

    raw = _parse_json_field(stmt.get("raw_json"))
    prev_report = _parse_json_field(stmt.get("validation_report_json"))
    prev_extracted = bank_review.printed_statement_summary(prev_report)
    count = req.transaction_count if 'transaction_count' in req.model_fields_set else prev_extracted.get('transaction_count')
    count_reason = (req.count_change_reason or '').strip()
    if count != prev_extracted.get('transaction_count') and prev_extracted.get('transaction_count') is not None and not count_reason:
        raise HTTPException(422, 'Explain why the printed transaction count is being corrected or cleared.')

    bank_name = (req.bank_name if req.bank_name is not None else stmt.get("bank_name") or "").strip()
    account_no = (req.account_no if req.account_no is not None else stmt.get("account_no") or "").strip()
    from_date = (req.from_date if req.from_date is not None else stmt.get("from_date") or "").strip()
    to_date = (req.to_date if req.to_date is not None else stmt.get("to_date") or "").strip()

    summary = {
        "opening_balance": req.opening_balance if "opening_balance" in req.model_fields_set else prev_extracted.get("opening_balance"),
        "closing_balance": req.closing_balance if "closing_balance" in req.model_fields_set else prev_extracted.get("closing_balance"),
        "total_debits": req.total_debits if "total_debits" in req.model_fields_set else prev_extracted.get("total_debits"),
        "total_credits": req.total_credits if "total_credits" in req.model_fields_set else prev_extracted.get("total_credits"),
        "transaction_count": count,
        **{key: prev_extracted[key] for key in ('debit_count', 'credit_count') if key in prev_extracted},
    }

    cleared = [k for k in ('opening_balance','closing_balance','total_debits','total_credits') if summary.get(k) is None and prev_extracted.get(k) is not None]
    if cleared and len((req.summary_change_reason or '').strip()) < 8:
        raise HTTPException(422,'Explain why a previously extracted summary value is being cleared after checking the source.')

    validator_rows = []
    for t in txns:
        tx_type = (str(t.get("tx_type") or "").strip() or "Payment")
        # Direction is authoritative; fall back to the legacy voucher encoding.
        type_hint = "Deposit" if (bank_review.transaction_direction(t) == 'Deposit') else "Withdrawal"
        suggested = tx_type if tx_type in _VALID_VOUCHER_TYPES else (
            "Receipt" if type_hint == "Deposit" else "Payment"
        )
        validator_rows.append(
            {
                "Date": t.get("tx_date"),
                "Description": t.get("narration"),
                "Amount": t.get("amount"),
                "Balance": t.get("balance"),
                "Type": type_hint,
                "Suggested_VoucherType": suggested,
                "pdf_page": t.get("pdf_page"),
            }
        )

    # User-driven edits in Review must remain authoritative: validate and flag,
    # but do not auto-correct transaction amount/type during revalidation.
    validation = bank_review.revalidate_transactions(validator_rows, summary, raw.get("statement"), prev_report)
    corrected = validation["transactions"]
    report = validation["report"]

    from accounting.extraction_review import invalidate, refresh
    from accounting.extraction_review import TOTALS, issue
    changed_fields = [k for k,v in summary.items() if (Decimal(str(v)) if v is not None and k in TOTALS else v) != (Decimal(str(prev_extracted[k])) if prev_extracted.get(k) is not None and k in TOTALS else prev_extracted.get(k))]
    if changed_fields:
        invalidate(report, [], ['amount'])
        review = report.get('review', {})
        for field,value in summary.items():
            if field in changed_fields:
                if field in TOTALS and not any(i['category']=='summary' and field in i['fields'] for i in review.get('issues',[])):
                    review.setdefault('issues',[]).append(issue(review.get('source_sha256'),'reviewer_summary_changed',fields=[field],category='summary',actions=['corrected'] if value is not None else ['totals_unavailable','corrected']))
                review.setdefault('summary_fields', {})[field] = {'status':'found' if value is not None else 'not_found','value':str(value) if value is not None else None,'origin':'reviewer','evidence':[]}
        review.setdefault('reviewer_summary', {}).update({k:str(v) if v is not None else None for k,v in summary.items() if k in changed_fields})
    refresh(report)

    tx_updates = []
    for db_row, c in zip(txns, corrected):
        next_mismatch = 1 if int(c.get("Math_Mismatch_Flag") or 0) else 0

        # Always sync every row so the UI (red # / flags) matches the validator even when
        # only math_mismatch_flag flips or the client state was stale.
        tx_updates.append(
            {
                "id": db_row["id"],
                "revision": db_row["revision"],
                "amount": db_row["amount"],
                "tx_type": db_row["tx_type"],
                "direction": db_row["direction"],
                "math_corrected": db_row["math_corrected"],
                "original_amount": db_row["original_amount"],
                "math_mismatch_flag": next_mismatch,
            }
        )

    raw["Account_Branch"] = bank_name
    raw["Account_Number"] = account_no
    raw["Statement_from_date"] = from_date
    raw["Statement_to_date"] = to_date
    raw["validation"] = report

    try:
        result = await database.apply_statement_revalidation(
            stmt_id,
            bank_name=bank_name,
            account_no=account_no,
            from_date=from_date,
            to_date=to_date,
            raw_json=raw,
            validation_report=report,
            tx_updates=tx_updates,
            expected_snapshot=bank_review.statement_snapshot(stmt),
            audit_details={'before': prev_extracted, 'after': summary, 'reason': req.summary_change_reason or count_reason}
                if summary != prev_extracted else None,
            firm_id=info["firm_id"],
            user_id=info["user_id"],
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    for tx in tx_updates:
        tx["revision"] = result["revisions"].get(tx["id"], tx["revision"])
    return JSONResponse(
        content={
            **result,
            "validation": report,
            # Additive diff payload for lightweight frontend patching.
            "tx_updates": tx_updates,
            "statement_patch": {
                "bank_name": bank_name,
                "account_no": account_no,
                "from_date": from_date,
                "to_date": to_date,
                "validation_status": report.get("status", ""),
                "validation_report_json": report,
                "review_revision": result["review_revision"],
            },
        }
    )


# ── Dashboard ─────────────────────────────────────────────────────────────────

@app.get("/api/dashboard/stats")
async def dashboard_stats(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    stats = await database.get_dashboard_stats(firm_id=firm_id)
    return JSONResponse(content=stats)


# ── Tally Integration ─────────────────────────────────────────────────────────

@app.get("/api/tally/status")
async def tally_status(authorization: Optional[str] = Header(None)):
    """Firm telemetry; live push uses the user's local Tally Bridge."""
    info = await _get_caller_info(authorization)
    cfg = await database.get_tally_config(_require_firm(info))
    base = {**(cfg or {})}
    base["push_via"] = "local_bridge"
    base["hint"] = (
        "Run GodValley Tally Bridge on the PC where Tally is open; in Review use Bridge to set "
        "http://127.0.0.1:17412 (default). Push sends XML through the bridge to Tally HTTP."
    )
    return JSONResponse(content=base)


@app.post("/api/tally/connect/report")
async def tally_connect_report(
    req: TallyConnectReportRequest,
    authorization: Optional[str] = Header(None),
):
    """Record the result of a real bridge->Tally ping from the browser.

    The backend itself can't reach Tally (Tally runs on the CA's local PC).
    The frontend posts what it saw so ``/api/tally/status`` reflects reality.
    """
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    await database.record_tally_connect(
        firm_id=firm_id,
        bridge_url=req.bridge_url,
        tally_url=req.tally_url,
        last_ping_ms=req.last_ping_ms,
        companies_seen=int(req.companies_seen or 0),
        connected=1 if req.connected else 0,
    )
    cfg = await database.get_tally_config(firm_id)
    return JSONResponse(content={"ok": True, "config": cfg})


@app.post("/api/tally/disconnect")
async def tally_disconnect(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    cfg = await database.get_tally_config(firm_id)
    await database.update_tally_config(firm_id, cfg["host"], cfg["port"], connected=0)
    return JSONResponse(content={"connected": False})


@app.post("/api/tally/sync")
async def tally_sync(req: TallySyncRequest, authorization: Optional[str] = Header(None)):
    """Reject unreserved legacy acknowledgments; bank posting now requires frozen evidence."""
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, req.statement_id)
    raise HTTPException(409, 'Refresh GodValley and use the bank posting prepare/result workflow. Unreserved posting acknowledgments are no longer accepted.')


@app.get("/api/statements/{stmt_id}/tally-history")
async def tally_push_history(stmt_id: int, authorization: Optional[str] = Header(None)):
    """List rows from this statement that have been pushed to Tally, newest first."""
    info = await _get_caller_info(authorization)
    await _require_statement_owned(info, stmt_id)
    items = await database.list_tally_push_history(stmt_id)
    return JSONResponse(content={"items": items})


# ── Entity Ledger Mappings (Narration Entity → Ledger Name) ───────────────────
# CA's explicit choice beats fuzzy matching on every future upload for that company.

@app.post("/api/entity-ledger/save")
async def save_entity_ledger(req: EntityLedgerRequest, authorization: Optional[str] = Header(None)):
    """Upsert entity→ledger mapping. Calling again overwrites — enabling correction."""
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, req.company_id)
    await database.upsert_entity_ledger_mapping(req.company_id, req.entity_name, req.ledger_name)
    return JSONResponse(content={"ok": True})


@app.get("/api/entity-ledger")
async def get_entity_ledger_mappings(company_id: int = Query(...), authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, company_id)
    mappings = await database.list_entity_ledger_mappings(company_id)
    return JSONResponse(content=mappings)


@app.delete("/api/entity-ledger")
async def delete_entity_ledger(
    company_id: int = Query(...),
    entity_name: str = Query(...),
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, company_id)
    ok = await database.delete_entity_ledger_mapping(company_id, entity_name.strip())
    if not ok:
        raise HTTPException(status_code=404, detail="Mapping not found")
    return JSONResponse(content={"ok": True})


@app.patch("/api/entity-ledger")
async def patch_entity_ledger(
    req: EntityLedgerRequest,
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    await _require_company_owned(info, req.company_id)
    ok = await database.update_entity_ledger_mapping(
        req.company_id, req.entity_name, req.ledger_name
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Mapping not found")
    return JSONResponse(content={"ok": True})


class UserProfilePatch(BaseModel):
    first_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)
    password: Optional[str] = Field(default=None, min_length=12, max_length=128)
    current_password: Optional[str] = Field(default=None, max_length=1024)


@app.patch("/api/user/profile")
async def patch_user_profile(
    req: UserProfilePatch,
    request: Request,
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    user_id = info.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if req.password is not None:
        await _limit_auth(request, f'user:{user_id}')
    try:
        updated = await database.update_user_profile(
            user_id, first_name=req.first_name, last_name=req.last_name,
            password=req.password, current_password=req.current_password,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if req.password is not None:
        user = await database.get_user_by_id(user_id)
        return identity.response(await _build_login_response(user,user['email']))
    updated.pop('session_version', None)
    return JSONResponse(content=updated)


from accounting.retention import create_router as retention_router
app.include_router(retention_router(accounting_pool,_get_caller_info,_require_firm))

from accounting.jobs_api import create_router as jobs_router
app.include_router(jobs_router(accounting_pool,_get_caller_info,_require_firm))

from accounting.bank_accounts import create_router as bank_account_router
app.include_router(bank_account_router(accounting_pool,_get_caller_info,_require_company_owned,_require_statement_owned,_require_firm_admin))

from accounting.bridge_api import create_router as bridge_router
app.include_router(bridge_router(accounting_pool,_get_caller_info,_require_firm_admin))

from accounting.identity_api import create_router as identity_router
app.include_router(identity_router(accounting_pool,_get_caller_info,_require_firm_admin,_limit_auth,_verify_google,_build_login_response))

# ── Tally Masters Cache (Companies / Ledgers / Groups / Voucher Types) ───────
# The local Tally Bridge is read-only against Tally; the browser forwards what it
# pulls to these endpoints so the picklists are shared firm-wide and survive
# cache clears / new browsers — replacing the old "type the company name yourself"
# and "pick from a hard-coded LEDGER_LIST" flows.

_VALID_MASTER_TYPES = {
    "company",
    "ledger",
    "group",
    "voucher_type",
}


@app.post("/api/tally/masters/sync")
async def tally_masters_sync(
    req: TallyMastersSyncRequest,
    authorization: Optional[str] = Header(None),
):
    """Cache one slice of Tally masters (one type, one Tally company) for the caller's firm."""
    if req.master_type not in _VALID_MASTER_TYPES:
        raise HTTPException(status_code=400, detail=f"master_type must be one of {sorted(_VALID_MASTER_TYPES)}")
    if req.master_type == "company" and req.tally_company:
        raise HTTPException(
            status_code=400,
            detail="tally_company must be empty when syncing the Companies list itself.",
        )
    if req.master_type != "company" and not req.tally_company.strip():
        raise HTTPException(
            status_code=400,
            detail=f"tally_company is required when syncing master_type={req.master_type!r}.",
        )
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    items = [it.dict() for it in req.items]
    counts = await database.upsert_tally_masters(
        firm_id=firm_id,
        master_type=req.master_type,
        tally_company=req.tally_company,
        items=items,
        replace=bool(req.replace),
    )
    return JSONResponse(content={"ok": True, **counts})


@app.get("/api/tally/masters/companies")
async def tally_masters_companies(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    items = await database.list_tally_masters(firm_id, "company")
    return JSONResponse(content={"items": items})


@app.get("/api/tally/masters/ledgers")
async def tally_masters_ledgers(
    company: str = Query("", description="Exact Tally company name; '' returns ledgers across all synced companies"),
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    items = await database.list_tally_masters(
        firm_id, "ledger", tally_company=(company if company else None)
    )
    return JSONResponse(content={"items": items})


@app.get("/api/tally/masters/groups")
async def tally_masters_groups(
    company: str = Query(""),
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    items = await database.list_tally_masters(
        firm_id, "group", tally_company=(company if company else None)
    )
    return JSONResponse(content={"items": items})


@app.get("/api/tally/masters/voucher-types")
async def tally_masters_voucher_types(
    company: str = Query(""),
    authorization: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    items = await database.list_tally_masters(
        firm_id, "voucher_type", tally_company=(company if company else None)
    )
    return JSONResponse(content={"items": items})


@app.post('/api/tally/masters/xml')
async def tally_master_xml(req: MasterXmlBody, authorization: Optional[str] = Header(None)):
    """Ledger master envelope. The browser sends this XML to the local bridge; it is not a voucher posting."""
    await _get_caller_info(authorization)
    try:
        xml = build_master_xml(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {'xml': xml}


@app.get("/api/tally/masters/status")
async def tally_masters_status(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    return JSONResponse(content=await database.get_tally_masters_status(firm_id))


@app.delete("/api/tally/masters")
async def tally_masters_reset(
    master_type: Optional[str] = Query(None),
    company: Optional[str] = Query(None, alias="tally_company"),
    authorization: Optional[str] = Header(None),
):
    """Drop part or all of the cached masters (e.g. after removing a Tally company)."""
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    if master_type and master_type not in _VALID_MASTER_TYPES:
        raise HTTPException(status_code=400, detail=f"master_type must be one of {sorted(_VALID_MASTER_TYPES)}")
    deleted = await database.delete_tally_masters(
        firm_id, master_type=master_type, tally_company=company
    )
    return JSONResponse(content={"ok": True, "deleted": deleted})


# ── Tally Masters: stock / inventory / cost-centre list endpoints ────────────


# ── Tally day-book vouchers (pulled from Tally → persisted → viewable) ───────




# ── Per-user Tally preferences (active company + auto-sync cadence) ──────────


@app.get("/api/user/tally-prefs")
async def get_tally_prefs(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    if not info.get("user_id"):
        raise HTTPException(status_code=401, detail="Authentication required")
    prefs = await database.get_user_tally_prefs(info["user_id"])
    return JSONResponse(content=prefs)


@app.patch("/api/user/tally-prefs")
async def patch_tally_prefs(
    req: TallyPrefsPatch, authorization: Optional[str] = Header(None)
):
    info = await _get_caller_info(authorization)
    if not info.get("user_id"):
        raise HTTPException(status_code=401, detail="Authentication required")
    await database.set_user_tally_prefs(
        info["user_id"],
        active_tally_company=req.active_tally_company,
        tally_auto_sync_minutes=req.tally_auto_sync_minutes,
    )
    prefs = await database.get_user_tally_prefs(info["user_id"])
    return JSONResponse(content={"ok": True, **prefs})


# ── Billing (Stripe + Razorpay) ────────────────────────────────────────────────


@app.get("/api/billing/addons")
async def billing_addons():
    addons = await database.list_subscription_addons()
    public = []
    for a in addons:
        public.append({
            "code": a["code"],
            "name": a["name"],
            "price_inr": a.get("price_inr", 0),
            "bonus_amount": a.get("bonus_amount", 0),
            "eligible_plans": a.get("eligible_plans") or ["plus", "pro"],
            **billing_service.checkout_availability(a, addon=True),
            "razorpay_amount": billing_service._razorpay_addon_amount(a) if a.get("code") == "tx_10k" else None,
        })
    return JSONResponse(content=public)


@app.get("/api/billing/plans")
async def billing_plans():
    plans = await database.list_subscription_plans()
    public = []
    for p in plans:
        public.append({
            "code": p["code"],
            "name": p["name"],
            "price_inr": p.get("price_inr", 0),
            "price_usd": p.get("price_usd", 0),
            "limits": p.get("limits") or {},
            **billing_service.checkout_availability(p),
        })
    return JSONResponse(content=public)


@app.get("/api/billing/status")
async def billing_status(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm_id = _require_firm(info)
    status = await database.get_firm_plan_limits(firm_id)
    status["caller_user_id"] = info["user_id"]
    pool = await accounting_pool()
    async with pool.acquire() as conn:
        change = await conn.fetchrow('SELECT target_plan,state,effective_at,retained_members FROM billing_changes WHERE firm_id=$1', firm_id)
        status['pending_change'] = dict(change, effective_at=change['effective_at'].isoformat()) if change else None
        jobs = await conn.fetch("SELECT * FROM billing_jobs WHERE firm_id=$1 AND kind='bank' AND state IN ('held','processing') ORDER BY created_at DESC LIMIT 100", firm_id)
        status['held_jobs'] = [entitlements.public_job(row) for row in jobs]
    return JSONResponse(content=status)


@app.post('/api/billing/checkout/stripe')
@app.post('/api/billing/portal/stripe')
@app.post('/api/billing/webhooks/stripe')
async def stripe_disabled():
    raise HTTPException(410, 'Stripe billing is disabled')


@app.post("/api/billing/checkout/razorpay")
async def billing_checkout_razorpay(
    req: BillingCheckoutRequest,
    authorization: Optional[str] = Header(None),
    idempotency_key: Optional[str] = Header(None),
):
    info = await _get_caller_info(authorization)
    firm_id, user = await _require_firm_admin(info)
    if bool(req.plan_code) == bool(req.addon):
        raise HTTPException(status_code=400, detail="Choose one plan or one add-on for checkout")
    try:
        result = await billing_service.create_razorpay_checkout(
            firm_id=firm_id,
            user_id=info["user_id"], request_key=idempotency_key,
            plan_code=req.plan_code,
            addon=req.addon,
            customer_email=user.get("email") or "",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return JSONResponse(content=result)


@app.post("/api/billing/webhooks/razorpay")
async def billing_webhook_razorpay(request: Request):
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 1024*1024:
            raise HTTPException(413, 'Webhook exceeds 1 MiB')
        payload.extend(chunk)
    payload = bytes(payload)
    sig = request.headers.get("X-Razorpay-Signature")
    try:
        result = await billing_service.handle_razorpay_webhook(payload, sig, request.headers.get("X-Razorpay-Event-Id"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return JSONResponse(content=result)


class BillingChangeRequest(BaseModel):
    plan_code: str
    retained_members: list[int]


@app.post('/api/billing/change')
async def billing_change(req: BillingChangeRequest, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm, _ = await _require_firm_admin(info)
    try:
        return await billing_service.change_plan(firm, info['user_id'], req.plan_code, req.retained_members)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get('/api/billing/payments')
async def billing_payments(authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm, _ = await _require_firm_admin(info)
    pool = await accounting_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT payment_id AS id,product,amount,currency,'paid' AS state,created_at FROM billing_receipts WHERE firm_id=$1 UNION ALL SELECT id,product,amount,currency,state,created_at FROM billing_checkouts WHERE firm_id=$1 AND state<>'paid' ORDER BY created_at DESC LIMIT 100", firm)
        return [dict(row, created_at=row['created_at'].isoformat()) for row in rows]


@app.get('/api/billing/payments/{payment_id}/receipt')
async def billing_receipt(payment_id: str, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    firm, _ = await _require_firm_admin(info)
    pool = await accounting_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow('SELECT * FROM billing_receipts WHERE firm_id=$1 AND payment_id=$2', firm, payment_id)
        if not row:
            raise HTTPException(404, 'Payment receipt not found')
    from starlette.responses import PlainTextResponse
    text = f"GodValley Accounting — Payment receipt\nPayment: {row['payment_id']}\nProduct: {row['product']}\nAmount: INR {row['amount']//100}.{row['amount']%100:02d}\nRecorded: {row['created_at'].isoformat()}\nThis is a payment acknowledgement, not a tax invoice.\n"
    return PlainTextResponse(text, headers={'Content-Disposition': 'attachment; filename="payment-receipt.txt"', 'Cache-Control': 'no-store'})


@app.get('/api/billing/jobs/{job_id}')
async def billing_job(job_id: str, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    pool = await accounting_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM billing_jobs WHERE id=$1 AND firm_id=$2 AND kind='bank'", job_id, _require_firm(info))
        if not row:
            raise HTTPException(404, 'Job not found')
    await _require_company_owned(info, row['company_id'])
    return entitlements.public_job(row)


@app.post('/api/billing/jobs/{job_id}/release')
async def release_billing_job(job_id: str, authorization: Optional[str] = Header(None)):
    info = await _get_caller_info(authorization)
    pool = await accounting_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM billing_jobs WHERE id=$1 AND firm_id=$2 AND kind='bank'", job_id, _require_firm(info))
        if not row:
            raise HTTPException(404, 'Job not found')
    await _require_company_owned(info, row['company_id'])
    if row['state'] != 'held':
        raise HTTPException(409, 'Only held jobs can be released')
    result = await entitlements.finish(pool, job_id, None, processing.persist, release_user=info['user_id'])
    return JSONResponse(status_code=200 if result['status'] == 'complete' else 202, content=result)


app.include_router(bank_review_router(_get_caller_info, _require_firm, _require_statement_owned, accounting_pool))


def _mount_frontend_spa() -> None:
    """Serve the Vite build. Deep links return index.html; /api is never a file."""
    assets_dir = os.path.join(_FRONTEND_DIST, "assets")
    if os.path.isdir(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str):
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path in ("docs", "openapi.json", "redoc")
            or full_path.startswith("docs/")
            or full_path.startswith("redoc/")
        ):
            raise HTTPException(status_code=404, detail="Not found")
        dist = _FRONTEND_DIST
        if not os.path.isdir(dist):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = os.path.normpath(os.path.join(dist, full_path))
        if full_path and candidate.startswith(os.path.normpath(dist) + os.sep) and os.path.isfile(candidate):
            return FileResponse(candidate)
        index_html = os.path.join(dist, "index.html")
        if os.path.isfile(index_html):
            return FileResponse(index_html)
        raise HTTPException(status_code=404, detail="Not found")


_mount_frontend_spa()


if __name__ == "__main__":
    import uvicorn
    port = get_settings().PORT
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
