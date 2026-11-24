import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.testclient import TestClient

async def no_headers(scope, receive, send):
    await send({"type":"http.response.start","status":201})
    await send({"type":"http.response.body","body":b"body"})

async def pass_through(request, call_next):
    return await call_next(request)

def response(app):
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 201 and r.content == b"body"

response(BaseHTTPMiddleware(no_headers, dispatch=pass_through))
response(SessionMiddleware(no_headers, secret_key="local-fixture"))
response(GZipMiddleware(no_headers, minimum_size=1))
