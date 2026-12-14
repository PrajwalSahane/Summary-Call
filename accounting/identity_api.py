"""Identity actions sharing the application's authentication and rate limits."""
from accounting import auth_work
import json
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from accounting import identity
import security


class EmailRequest(BaseModel):
    email: str = Field(min_length=3,max_length=254)


    @field_validator('email')
    @classmethod
    def valid_email(cls,value):
        import re
        value=identity.email_key(value)
        if not re.fullmatch(r'[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+',value):
            raise ValueError('Use a valid email address')
        return value


class CompleteRequest(BaseModel):
    token: str = Field(min_length=32,max_length=256)
    password: str = Field(min_length=12,max_length=128)


class LinkRequest(BaseModel):
    id_token: str = Field(min_length=1,max_length=20000)
    password: str = Field(min_length=1,max_length=128)


def create_router(pool,caller,admin,limit,verify_google,login_response):
    router = APIRouter(prefix='/api')

    @router.post('/auth/recovery')
    async def recovery(body:EmailRequest,request:Request,authorization:str|None=Header(None)):
        await limit(request,body.email)
        claims=None
        if authorization:
            claims=security.decode_access_token(security.extract_bearer(authorization) or '')
            if not claims:raise HTTPException(401,'Recovery session expired')
        return await identity.request_recovery(await pool(),body.email,claims)

    @router.post('/auth/verification/resend')
    async def resend(body:EmailRequest,request:Request):
        await limit(request,body.email)
        return await identity.resend_verification(await pool(),body.email)

    @router.post('/auth/complete')
    async def complete(body:CompleteRequest,request:Request):
        await limit(request)
        return await identity.complete_challenge(await pool(),body.token,body.password)

    @router.post('/auth/logout')
    async def logout(request:Request):
        identity.check_origin(request)
        return await identity.logout(await pool(),request.cookies.get(identity.COOKIE,''))

    @router.post('/auth/google/link')
    async def link(body:LinkRequest,request:Request,authorization:str|None=Header(None)):
        await limit(request)
        info = await caller(authorization)
        if not info.get('user_id'):
            raise HTTPException(401,'Sign in first')
        claims = await verify_google(body.id_token)
        db = await pool()
        async with db.acquire() as conn, conn.transaction():
            user = await conn.fetchrow('SELECT * FROM users WHERE id=$1 FOR UPDATE',info['user_id'])
            if not user or not user['email_verified_at'] or user['identity_conflict'] or user['is_active']!=1 or user['deleted_at']:
                raise HTTPException(403,'Verify this account first')
            if identity.email_key(user['email']) != identity.email_key(claims['email']):
                raise HTTPException(409,'Google email must match your verified account')
            if not (await auth_work.run(security.verify_password,user['password'],body.password))[0]:
                raise HTTPException(403,'Current password is incorrect')
            if user['google_sub'] not in (None,'',claims['sub']) or await conn.fetchval('SELECT 1 FROM users WHERE google_sub=$1 AND id<>$2',claims['sub'],user['id']):
                raise HTTPException(409,'Google identity is already linked')
            updated = await conn.fetchrow('UPDATE users SET google_sub=$2,session_version=session_version+1 WHERE id=$1 RETURNING *',user['id'],claims['sub'])
            await conn.execute('UPDATE auth_sessions SET revoked_at=NOW() WHERE user_id=$1',user['id'])
            await conn.execute('INSERT INTO operation_audit(action,actor,details) VALUES($1,$2,$3::jsonb)', 'google_linked',str(user['id']),json.dumps({'user_id':user['id']}))
        return identity.response(await login_response(dict(updated),updated['email']))

    @router.get('/users/invitations')
    async def invitations(authorization:str|None=Header(None)):
        firm,_ = await admin(await caller(authorization))
        async with (await pool()).acquire() as conn:
            rows = await conn.fetch('SELECT id,email,expires_at,revoked_at,consumed_at FROM firm_invitations WHERE firm_id=$1 ORDER BY expires_at DESC LIMIT 100',firm)
        return [dict(row) for row in rows]

    @router.post('/users/invitations')
    async def invite(body:EmailRequest,request:Request,authorization:str|None=Header(None)):
        await limit(request,body.email)
        firm,user = await admin(await caller(authorization))
        return await identity.invite(await pool(),firm,user['id'],body.email)

    @router.delete('/users/invitations/{invitation_id}')
    async def revoke(invitation_id:UUID,authorization:str|None=Header(None)):
        firm,_ = await admin(await caller(authorization))
        async with (await pool()).acquire() as conn:
            await conn.execute('UPDATE firm_invitations SET revoked_at=NOW() WHERE id=$1 AND firm_id=$2',invitation_id,firm)
        return {'ok':True}
    return router
