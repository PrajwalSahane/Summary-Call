// Optional. An Origin Rule is the simpler way to send godvalley.ai/v1* to this
// server. Use this Worker only if a rule cannot set the origin host.
//
// Dashboard route: godvalley.ai/v1*
// The path, including /v1, is forwarded unchanged. The apex (/) is not handled
// here, so the for-sale page stays on whatever origin the rest of the zone uses.

const ORIGIN = 'https://92-4-67-252.sslip.io'

export default {
  async fetch(request) {
    const incoming = new URL(request.url)
    if (!incoming.pathname.startsWith('/v1')) {
      return new Response('Not found', { status: 404 })
    }
    const target = new URL(incoming.pathname + incoming.search, ORIGIN)
    const headers = new Headers(request.headers)
    headers.set('Host', target.host)
    return fetch(new Request(target, {
      method: request.method,
      headers,
      body: request.body,
      redirect: 'manual',
    }))
  },
}
