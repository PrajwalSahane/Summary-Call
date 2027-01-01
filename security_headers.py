"""Response protections that do not interfere with the app's OAuth or local bridge."""
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

# React inline styles need style-src 'unsafe-inline'. Scripts stay same-origin
# except the Google Identity and Razorpay checkout loaders the SPA already uses.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://accounts.google.com https://checkout.razorpay.com; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self'; "
    "connect-src 'self' http://127.0.0.1:* http://localhost:* "
    "https://accounts.google.com https://api.razorpay.com https://checkout.razorpay.com "
    "https://lumberjack.razorpay.com; "
    "frame-src https://accounts.google.com https://api.razorpay.com https://checkout.razorpay.com; "
    "frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
)


class RequestSizeMiddleware:
    """Bound bytes as ASGI receives them, including chunked multipart requests."""
    def __init__(self, app, *, json_limit=32 * 1024 * 1024, upload_limit=104 * 1024 * 1024):
        self.app, self.json_limit, self.upload_limit = app, json_limit, upload_limit

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        limit = self.upload_limit if headers.get(b'content-type', b'').startswith(b'multipart/form-data') else self.json_limit
        try:
            length = int(headers.get(b'content-length', b'0'))
            if length < 0:
                raise ValueError
        except ValueError:
            return await JSONResponse({'detail': 'Invalid Content-Length'}, status_code=400)(scope, receive, send)
        if length > limit:
            return await JSONResponse({'detail': 'Request body is too large'}, status_code=413)(scope, receive, send)
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            if message['type'] == 'http.request':
                received += len(message.get('body', b''))
                if received > limit:
                    raise HTTPException(413, 'Request body is too large')
            return message

        await self.app(scope, bounded_receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        async def protected_send(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers['X-Content-Type-Options'] = 'nosniff'
                headers['X-Frame-Options'] = 'DENY'
                headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
                headers['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
                if scope['path'].startswith('/api/'):
                    headers['Cache-Control'] = 'no-store'
                if scope.get('scheme') == 'https':
                    headers['Strict-Transport-Security'] = 'max-age=31536000'
            await send(message)
        await self.app(scope, receive, protected_send)
