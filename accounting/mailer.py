"""Bounded SMTP outbox. Tokens are materialized only while sending."""
import asyncio
import json
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlencode

from accounting.identity import challenge_token
from settings import get_settings


def send(recipient, subject, payload):
    config = get_settings()
    message = EmailMessage()
    message['From'], message['To'], message['Subject'] = config.SMTP_FROM, recipient, subject
    if payload.get('challenge_id'):
        query = {'action':payload['kind'],'token':challenge_token(payload['challenge_id'])}
        url = config.APP_PUBLIC_URL.rstrip('/') + '/account#' + urlencode(query)
        text = 'Complete this request only if you intended it.\n\n' + url + '\n\nIf you did not request this, ignore this email.'
    else:
        text = payload['message']
    message.set_content(text)
    cls = smtplib.SMTP_SSL if config.SMTP_IMPLICIT_TLS else smtplib.SMTP
    args = {'timeout':20}
    if config.SMTP_IMPLICIT_TLS:
        args['context'] = ssl.create_default_context()
    with cls(config.SMTP_HOST,config.SMTP_PORT,**args) as client:
        if not config.SMTP_IMPLICIT_TLS:
            client.starttls(context=ssl.create_default_context())
        client.login(config.SMTP_USERNAME,config.SMTP_PASSWORD)
        client.send_message(message)


async def drain(pool):
    if not get_settings().SMTP_HOST:
        return
    for _ in range(2):
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("SELECT * FROM mail_outbox WHERE state='pending' AND next_attempt<=NOW() ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1")
            if not row:
                break
            try:
                await asyncio.to_thread(send,row['recipient'],row['subject'],json.loads(row['payload']))
                await conn.execute("UPDATE mail_outbox SET state='sent' WHERE id=$1",row['id'])
            except Exception:
                await conn.execute("UPDATE mail_outbox SET attempts=attempts+1,state=CASE WHEN attempts>=7 THEN 'review' ELSE 'pending' END,next_attempt=NOW()+INTERVAL '5 minutes' WHERE id=$1",row['id'])
