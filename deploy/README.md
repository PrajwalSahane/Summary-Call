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

## Client IP (Cloudflare Worker -> origin.godvalley.ai -> Caddy -> app)

The app container's socket peer is Caddy, so rate limits must not use that address.
Caddy trusts Cloudflare's published ranges (see `deploy/Caddyfile`, fetched
2026-12-14) and therefore keeps the Worker's `X-Forwarded-For` and appends the
Cloudflare edge that connected. The app trusts only the Docker networks in
`TRUSTED_PROXY_CIDRS`, then skips one extra hop.

Set these on the app. They are read at process start; no image rebuild is required.

```dotenv
TRUSTED_PROXY_CIDRS=172.16.0.0/12,10.0.0.0/8,127.0.0.1/32
TRUSTED_PROXY_HOPS=1
TRUST_CF_CONNECTING_IP=1
```

`TRUST_CF_CONNECTING_IP=1` prefers `CF-Connecting-IP` when the socket peer is in
`TRUSTED_PROXY_CIDRS`. The Worker copies that header from the visitor request.
With the flag off, hop 1 selects the visitor from `X-Forwarded-For: <visitor>, <cloudflare edge>`.
A client that connects straight to the app cannot supply either header: its peer
is not in the trusted list. Statement uploads stay limited per signed-in user
(60 per hour) and do not use this address.

Refresh the ranges in `deploy/Caddyfile` from <https://www.cloudflare.com/ips-v4>
and <https://www.cloudflare.com/ips-v6> when Cloudflare changes them. If the
compose network is not inside `172.16.0.0/12` or `10.0.0.0/8`, add that CIDR to
`TRUSTED_PROXY_CIDRS`.
