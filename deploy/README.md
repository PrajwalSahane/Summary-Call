# Docker deploy

Copy `.env.example` to `.env`, fill the secrets, and run `docker compose up -d --build`.
Do not commit `.env`. Production still refuses to start until `SMTP_HOST`,
`SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM` are set and `APP_PUBLIC_URL`
starts with `https://`.

## godvalley.ai/v1

The apex `https://godvalley.ai/` is a separate for-sale page. Cloudflare sends only
`https://godvalley.ai/v1*` to this server and does not strip `/v1`. The container
sees paths such as `/v1/api/ready` and `/v1/login`.

Set these in `.env` and rebuild. `VITE_BASE_PATH` is a build arg; changing it
requires `docker compose up -d --build`.

```dotenv
APP_ENV=production
APP_DOMAIN=92-4-67-252.sslip.io
APP_PUBLIC_URL=https://godvalley.ai
APP_BASE_PATH=/v1
VITE_BASE_PATH=/v1
CORS_ALLOW_ORIGINS=https://godvalley.ai
GOOGLE_CLIENT_ID=<same public client id as VITE_GOOGLE_CLIENT_ID>
VITE_GOOGLE_CLIENT_ID=<same public client id>
```

Also set `APP_SECRET_KEY`, the database, and the four SMTP values. Mail links are
`https://godvalley.ai/v1/account#...`. In Google Cloud, the authorized JavaScript
origin is `https://godvalley.ai`. The sign-in button is the page
`https://godvalley.ai/v1/login`. The Razorpay webhook URL is
`https://godvalley.ai/v1/api/billing/webhooks/razorpay`.

`APP_DOMAIN` may list more than one host, separated by commas, for example
`92-4-67-252.sslip.io, books.example.com`. Each name must reach this VM on ports
80 and 443 so Caddy can complete HTTP-01.

## Cloudflare

Use an Origin Rule, not a Worker, unless you already need custom edge code.

1. DNS for `92-4-67-252.sslip.io` points at the VM and is not proxied (grey cloud).
   Open ports 80 and 443 on the VM. Caddy obtains a certificate for that name with
   HTTP-01. Let's Encrypt connects to the VM directly.
2. SSL/TLS mode for the `godvalley.ai` zone is Full (strict). Cloudflare's edge
   certificate covers `godvalley.ai`. The origin certificate covers
   `92-4-67-252.sslip.io`.
3. Origin Rule, when hostname is `godvalley.ai` and the URI path starts with `/v1`:
   - Resolve the origin to `92-4-67-252.sslip.io` (destination port 443).
   - Rewrite the Host header to `92-4-67-252.sslip.io` so the certificate matches.
   - Leave the path unchanged, including `/v1`.

HTTP-01 for `godvalley.ai` itself does not work with this split. The challenge URL
is `/.well-known/acme-challenge/...`, which is not under `/v1`, so it hits the
for-sale origin instead of Caddy. Do not put `godvalley.ai` in `APP_DOMAIN` unless
that name's port 80 reaches this VM.

`deploy/cloudflare-worker.js` is a fallback that does the same forward. Attach it
to the route `godvalley.ai/v1*` only. A Worker on `godvalley.ai/*` would take the
apex away from the for-sale page.

Inside the container, `/api/ready` still answers so an older probe keeps working.
The public probe is `/v1/api/ready`. Interactive `/docs` stays off in production.
