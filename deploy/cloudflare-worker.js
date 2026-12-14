// Optional. An Origin Rule is the simpler way to send godvalley.ai/v1* to this
// server. Use this Worker only if a rule cannot set the origin host.
//
// Dashboard route: godvalley.ai/v1*
// The path, including /v1, is forwarded unchanged. The apex (/) is not handled
// here, so the for-sale page stays on whatever origin the rest of the zone uses.

const ORIGIN = 'https://origin.godvalley.ai'

export default {
  async fetch(request) {
    const incoming = new URL(request.url)
    if (!incoming.pathname.startsWith('/v1')) {
      return new Response('Not found', { status: 404 })
    }
    const target = new URL(incoming.pathname + incoming.search, ORIGIN)
    const headers = new Headers(request.headers)
    const visitor = request.headers.get('CF-Connecting-IP') || ''
    headers.set('Host', target.host)
    // Caddy keeps X-Forwarded-For only when the connecting IP is in trusted_proxies.
    // CF-Connecting-IP is the visitor; the app uses it when TRUST_CF_CONNECTING_IP=1.
    if (visitor) {
      headers.set('CF-Connecting-IP', visitor)
      headers.set('X-Forwarded-For', visitor)
    }
    headers.set('X-Forwarded-Host', incoming.host)
    headers.set('X-Forwarded-Proto', incoming.protocol.replace(':', ''))
    return fetch(new Request(target, {
      method: request.method,
      headers,
      body: request.body,
      redirect: 'manual',
    }))
  },
}
