import httpx
import pytest
from fastapi import FastAPI, Request, UploadFile, File
from security_headers import RequestSizeMiddleware


@pytest.mark.parametrize('multipart', [False, True])
@pytest.mark.parametrize('declared', [None, '1000', '1'])
async def test_oversized_bodies_stop_before_endpoint(multipart, declared):
    app = FastAPI()
    app.add_middleware(RequestSizeMiddleware, json_limit=10, upload_limit=10)
    entered = []

    @app.post('/raw')
    async def raw(request: Request):
        content = await request.body()
        entered.append(True)
        return len(content)

    @app.post('/file')
    async def file(file: UploadFile = File(...)):
        entered.append(True)
        return file.filename

    async def content():
        yield b'--qa\r' if multipart else b'12345'
        yield b'\nContent-Disposition: form-data' if multipart else b'678901'
    headers = {'Content-Type': 'multipart/form-data; boundary=qa' if multipart else 'application/json'}
    if declared is not None:
        headers['Content-Length'] = declared
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/file' if multipart else '/raw', headers=headers, content=content())
    assert response.status_code == 413
    assert not entered


async def test_body_at_limit_is_accepted():
    app = FastAPI()
    app.add_middleware(RequestSizeMiddleware, json_limit=10)

    @app.post('/')
    async def read(request: Request):
        return {'size': len(await request.body())}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.post('/', content=b'1234567890')).json() == {'size': 10}
