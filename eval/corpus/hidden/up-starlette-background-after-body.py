import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

import asyncio
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route

def assert_order(streamed):
    event_order = []

    async def background():
        event_order.append("background")

    async def parts():
        yield b"first"
        yield b"second"

    async def endpoint(request):
        callback = BackgroundTask(background)
        if streamed:
            return StreamingResponse(parts(), background=callback)
        return PlainTextResponse("content", background=callback)

    async def forwards(request, call_next):
        return await call_next(request)

    async def send(message):
        if message["type"] == "http.response.body" and not message.get("more_body"):
            event_order.append("final body")
        await asyncio.sleep(0.02)

    async def receive():
        return {"type":"http.disconnect"}

    app = Starlette(routes=[Route("/",endpoint)], middleware=[Middleware(BaseHTTPMiddleware,dispatch=forwards)])
    scope = {"type":"http","method":"GET","path":"/","headers":[],"query_string":b"",
             "root_path":"","scheme":"http","server":("test",80),"client":("fixture",1),
             "http_version":"1.1","asgi":{"spec_version":"2.4"}}
    asyncio.run(app(scope, receive, send))
    assert event_order == ["final body","background"]

assert_order(True)
assert_order(False)
