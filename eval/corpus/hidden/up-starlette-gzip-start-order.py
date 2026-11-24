import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

import asyncio
from starlette.middleware.gzip import GZipMiddleware

def assert_immediate(response_headers):
    reached = []

    async def send(event):
        reached.append(event["type"])

    async def receive():
        return {"type":"http.disconnect"}

    async def source(scope, receive, downstream):
        await downstream({"type":"http.response.start","status":200,"headers":response_headers})
        assert reached == ["http.response.start"]
        await downstream({"type":"http.response.body","body":b"example"})

    scope = {"type":"http","method":"GET","path":"/","headers":[(b"accept-encoding",b"gzip")]}
    asyncio.run(GZipMiddleware(source)(scope, receive, send))
    assert reached == ["http.response.start","http.response.body"]

assert_immediate([(b"content-encoding",b"identity")])
assert_immediate([(b"content-type",b"text/event-stream")])
