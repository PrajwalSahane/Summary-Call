"""Verified identity, one-use challenges, and revocable sessions."""
from accounting import auth_work
import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from fastapi.responses import JSONResponse

import security
from accounting import entitlements
from settings import get_settings

COOKIE = 'accounting_refresh'


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def email_key(email):
    return email.strip().lower()


def challenge_token(identifier):
    # Outbox stores the random identifier, never the redeemable bearer token.
    return hmac.new(security._secret().encode(), ('email-challenge:' + str(identifier)).encode(), 'sha256').hexdigest()


def password_check(password):
    if not 12 <= len(password) <= 128 or not password.strip():
        raise HTTPException(422, 'Use a nonblank password between 12 and 128 characters')


def require_mail():
    config = get_settings()
    if not all((config.SMTP_HOST, config.SMTP_FROM, config.SMTP_USERNAME, config.SMTP_PASSWORD)):
        raise HTTPException(503, 'Email delivery is not configured. Contact the operator.')
    if config.production and not config.APP_PUBLIC_URL.startswith('https://'):
        raise HTTPException(503, 'Secure application URL is not configured')


async def queue_challenge(conn, email, purpose, payload=None, user_id=None):
    identifier = uuid.uuid4()
    token = challenge_token(identifier)
    minutes = 30 if purpose == 'reset' else 24 * 60
    await conn.execute('UPDATE auth_challenges SET consumed_at=NOW() WHERE email=$1 AND purpose=$2 AND consumed_at IS NULL', email, purpose)
    await conn.execute('''INSERT INTO auth_challenges(id,digest,purpose,email,user_id,payload,expires_at)
        VALUES($1,$2,$3,$4,$5,$6::jsonb,NOW()+$7*INTERVAL '1 minute')''', identifier,digest(token),purpose,email,user_id,json.dumps(payload or {}),minutes)
    await conn.execute('INSERT INTO mail_outbox(recipient,subject,payload) VALUES($1,$2,$3::jsonb)', email,
                       'Complete your account verification' if purpose == 'verify' else 'Reset your password',
                       json.dumps({'challenge_id':str(identifier), 'kind':purpose}))
    return identifier


async def request_registration(pool, fields):
    require_mail()
    email = email_key(fields['email'])
    payload = {k:v for k,v in fields.items() if k != 'password'}
    payload['email'] = email
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))', 'identity:' + email)
        if not await conn.fetchval('SELECT 1 FROM users WHERE lower(btrim(email))=$1',email):
            await queue_challenge(conn,email,'verify',payload)
    return {'message':'If this address is eligible, a verification link will arrive shortly. Choose your password after verifying.'}


async def request_recovery(pool, email, recovery_claims=None):
    require_mail()
    email = email_key(email)
    async with pool.acquire() as conn, conn.transaction():
        if recovery_claims is not None:
            try:sid=uuid.UUID(recovery_claims.get('session_id') or '')
            except ValueError:raise HTTPException(401,'Recovery session expired') from None
            valid=await conn.fetchval('''SELECT 1 FROM auth_sessions a JOIN users u ON u.id=a.user_id WHERE a.id=$1 AND a.user_id=$2
                AND a.scope='recovery' AND a.revoked_at IS NULL AND a.expires_at>NOW() AND a.version=u.session_version AND lower(btrim(u.email))=$3''',sid,recovery_claims['user_id'],email)
            if not valid:raise HTTPException(401,'Recovery session expired')
        row = await conn.fetchrow('SELECT * FROM users WHERE lower(btrim(email))=$1 AND NOT identity_conflict AND deleted_at IS NULL',email)
        if row and row['is_active'] == 1:
            await queue_challenge(conn,email,'reset',user_id=row['id'])
    return {'message':'If this address is eligible, a recovery link will arrive shortly.'}


async def resend_verification(pool,email):
    require_mail()
    email=email_key(email)
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))','identity:'+email)
        pending=await conn.fetchrow("SELECT payload FROM auth_challenges WHERE email=$1 AND purpose='verify' AND consumed_at IS NULL ORDER BY created_at DESC LIMIT 1",email)
        if pending and not await conn.fetchval('SELECT 1 FROM users WHERE lower(btrim(email))=$1',email):
            await queue_challenge(conn,email,'verify',entitlements.json_value(pending['payload']))
    return {'message':'If this address has a pending registration, a verification link will arrive shortly.'}


async def complete_challenge(pool, token, password):
    from Database import supabasedb as db
    password_check(password)
    async with pool.acquire() as conn, conn.transaction(), entitlements.bound(conn):
        candidate=await conn.fetchrow('SELECT * FROM auth_challenges WHERE digest=$1 AND consumed_at IS NULL AND expires_at>NOW()',digest(token))
        if not candidate:
            raise HTTPException(400,'This link has expired or has already been used')
        payload=entitlements.json_value(candidate['payload'])
        if candidate['purpose']=='verify' and payload.get('invite_code'):
            firm=await conn.fetchval('SELECT firm_id FROM firm_invitations WHERE digest=$1 AND email=$2',digest(payload['invite_code']),candidate['email'])
            if firm is not None:await entitlements.lock(conn,firm)
        # Match signup/resend and invitation lock order before taking the one-use row.
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))','identity:'+candidate['email'])
        row = await conn.fetchrow('SELECT * FROM auth_challenges WHERE digest=$1 AND consumed_at IS NULL AND expires_at>NOW() FOR UPDATE',digest(token))
        if not row:
            raise HTTPException(400,'This link has expired or has already been used')
        if row['purpose'] == 'verify':
            data = entitlements.json_value(row['payload'])
            invitation = None
            if data.get('invite_code'):
                invitation = await consume_invitation(conn,data['invite_code'],row['email'])
            result = await db.create_user(data['first_name'],data.get('last_name',''),row['email'],data.get('mobile',''),password,
                'tax_professional' if invitation else 'admin', firm_id=invitation['firm_id'] if invitation else None,
                new_firm_name=data.get('firm_name'),email_verified=True)
            if result.get('error'):
                raise HTTPException(409,result['error'])
        else:
            hashed = await auth_work.run(security.hash_password,password)
            user = await conn.fetchrow('SELECT * FROM users WHERE id=$1 FOR UPDATE',row['user_id'])
            if not user or user['identity_conflict'] or user['deleted_at'] or user['is_active'] != 1:
                raise HTTPException(409,'Account requires operator recovery')
            await conn.execute("UPDATE users SET password=$2,email_verified_at=NOW(),session_version=session_version+1 WHERE id=$1",user['id'],hashed)
            await conn.execute('UPDATE auth_sessions SET revoked_at=NOW() WHERE user_id=$1',user['id'])
        await conn.execute('UPDATE auth_challenges SET consumed_at=NOW() WHERE email=$1 AND consumed_at IS NULL',row['email'])
    return {'message':'Email verified. Sign in with your new password.'}


async def issue_session(pool,user):
    if user.get('identity_conflict') or user.get('deleted_at') or not user.get('email_verified_at') or user.get('is_active',1) != 1:
        raise HTTPException(403,detail={'code':'email_verification_required','message':'Verify your email and choose a new password using account recovery before continuing.'})
    identifier, raw = uuid.uuid4(),secrets.token_urlsafe(48)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('''INSERT INTO auth_sessions(id,user_id,version,expires_at) VALUES($1,$2,$3,NOW()+$4*INTERVAL '1 second')''',
            identifier,user['id'],user.get('session_version',0),get_settings().REFRESH_TOKEN_TTL_SECONDS)
        await conn.execute('INSERT INTO auth_refresh_tokens(digest,session_id) VALUES($1,$2)',digest(raw),identifier)
    return security.create_access_token(user['id'],user['email'],user.get('session_version',0),str(identifier)),raw


async def recovery_session(pool,user):
    if user.get('identity_conflict') or user.get('deleted_at') or user.get('is_active',1)!=1:
        raise HTTPException(403,'Account requires operator recovery')
    identifier=uuid.uuid4()
    async with pool.acquire() as conn,conn.transaction():
        await conn.execute("UPDATE auth_sessions SET revoked_at=NOW() WHERE user_id=$1 AND scope='recovery' AND revoked_at IS NULL",user['id'])
        await conn.execute("INSERT INTO auth_sessions(id,user_id,version,expires_at,scope) VALUES($1,$2,$3,NOW()+INTERVAL '30 minutes','recovery')",identifier,user['id'],user.get('session_version',0))
    return {'code':'email_verification_required','message':'Verify your mailbox and choose a fresh password to restore access.',
        'recovery_token':security.create_access_token(user['id'],user['email'],user.get('session_version',0),str(identifier))}


async def session_valid(pool,claims):
    try:
        sid=uuid.UUID(claims.get('session_id') or '')
    except (ValueError,TypeError):
        return False
    async with pool.acquire() as conn:
        return bool(await conn.fetchval('''SELECT 1 FROM auth_sessions WHERE id=$1 AND user_id=$2 AND version=$3
            AND scope='application' AND revoked_at IS NULL AND expires_at>NOW()''',sid,claims['user_id'],claims['session_version']))


def check_origin(request):
    origin = request.headers.get('origin','').rstrip('/')
    config = get_settings()
    allowed = {config.browser_origin, config.APP_PUBLIC_URL.rstrip('/'), *config.cors_origins}
    if origin not in allowed:
        raise HTTPException(403,'A trusted application origin is required')


async def rotate_session(pool,raw):
    failure = None
    result = None
    async with pool.acquire() as conn, conn.transaction():
        token = await conn.fetchrow('SELECT * FROM auth_refresh_tokens WHERE digest=$1',digest(raw))
        if not token:
            raise HTTPException(401,'Sign in again')
        session = await conn.fetchrow('SELECT * FROM auth_sessions WHERE id=$1 FOR UPDATE',token['session_id'])
        token = await conn.fetchrow('SELECT * FROM auth_refresh_tokens WHERE digest=$1 FOR UPDATE',digest(raw))
        user = await conn.fetchrow('SELECT * FROM users WHERE id=$1',session['user_id'])
        if session['scope']!='application' or token['used_at'] or session['revoked_at'] or session['expires_at']<=datetime.now(timezone.utc) or not user or user['is_active'] != 1 or user['session_version'] != session['version'] or user['identity_conflict'] or user['deleted_at'] or not user['email_verified_at']:
            await conn.execute('UPDATE auth_sessions SET revoked_at=NOW() WHERE id=$1',session['id'])
            failure = HTTPException(401,'Session expired or reused. Sign in again.')
        else:
            raw = secrets.token_urlsafe(48)
            await conn.execute('UPDATE auth_refresh_tokens SET used_at=NOW() WHERE digest=$1',token['digest'])
            await conn.execute('INSERT INTO auth_refresh_tokens(digest,session_id) VALUES($1,$2)',digest(raw),session['id'])
            result = (security.create_access_token(user['id'],user['email'],user['session_version'],str(session['id'])),raw,
                      max(0,int((session['expires_at']-datetime.now(timezone.utc)).total_seconds())))
    if failure:
        raise failure
    return result


def response(payload,status=200,max_age=None):
    payload = dict(payload)
    raw = payload.pop('_refresh',None)
    result = JSONResponse(payload,status_code=status)
    if raw:
        config = get_settings()
        result.set_cookie(COOKIE,raw,httponly=True,secure=config.production,samesite='strict',path=config.refresh_cookie_path,
                          max_age=max_age if max_age is not None else config.REFRESH_TOKEN_TTL_SECONDS)
    return result


async def logout(pool,raw):
    async with pool.acquire() as conn:
        await conn.execute('''UPDATE auth_sessions SET revoked_at=NOW() WHERE id IN
            (SELECT session_id FROM auth_refresh_tokens WHERE digest=$1)''',digest(raw))
    result = JSONResponse({'ok':True})
    config = get_settings()
    result.delete_cookie(COOKIE,path=config.refresh_cookie_path,httponly=True,secure=config.production,samesite='strict')
    return result


async def consume_invitation(conn,token,email):
    firm=await conn.fetchval('SELECT firm_id FROM firm_invitations WHERE digest=$1 AND email=$2',digest(token),email_key(email))
    if firm is not None:await entitlements.lock(conn,firm)
    invitation = await conn.fetchrow('''SELECT * FROM firm_invitations WHERE digest=$1 AND email=$2
        AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>NOW() FOR UPDATE''',digest(token),email_key(email))
    if not invitation:
        raise HTTPException(422,'Invitation has expired, was revoked, or belongs to a different email')
    await conn.execute('UPDATE firm_invitations SET consumed_at=NOW() WHERE id=$1',invitation['id'])
    return invitation


async def invite(pool,firm,user,email):
    require_mail()
    email = email_key(email)
    identifier = uuid.uuid4()
    token = challenge_token(identifier)
    async with pool.acquire() as conn, conn.transaction():
        await entitlements.authorize(conn,firm,user,admin=True)
        await conn.execute('UPDATE firm_invitations SET revoked_at=NOW() WHERE firm_id=$1 AND email=$2 AND consumed_at IS NULL',firm,email)
        await conn.execute('''INSERT INTO firm_invitations(id,firm_id,email,digest,created_by,expires_at)
            VALUES($1,$2,$3,$4,$5,NOW()+INTERVAL '7 days')''',identifier,firm,email,digest(token),user)
        await conn.execute('INSERT INTO mail_outbox(recipient,subject,payload) VALUES($1,$2,$3::jsonb)',email,'Invitation to your accounting workspace',
            json.dumps({'challenge_id':str(identifier),'kind':'invite'}))
    return {'id':str(identifier),'email':email}
