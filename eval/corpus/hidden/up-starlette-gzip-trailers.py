import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

import asyncio
import gzip
from starlette.middleware.gzip import GZipMiddleware

def collect(encoding, stream):
    events = []

    async def source(scope, receive, send):
        await send({"type":"http.response.start","status":200,"headers":[],"trailers":True})
        if stream:
            await send({"type":"http.response.body","body":b"a"*830,"more_body":True})
        await send({"type":"http.response.body","body":b"b"*920})
        await send({"type":"http.response.trailers","headers":[(b"x-finished",b"yes")]})

    async def receive():
        return {"type":"http.disconnect"}

    async def send(event):
        events.append(event)

    scope = {"type":"http","method":"GET","path":"/","headers":[(b"accept-encoding",encoding)]}
    asyncio.run(GZipMiddleware(source, minimum_size=1)(scope, receive, send))
    assert events[0].get("trailers") is True
    assert events[-1]["headers"] == [(b"x-finished",b"yes")]
    headers = dict(events[0]["headers"])
    assert b"content-length" not in headers
    body = b"".join(event["body"] for event in events if event["type"] == "http.response.body")
    assert (gzip.decompress(body) if encoding == b"gzip" else body) == (b"a"*830 if stream else b"") + b"b"*920

collect(b"gzip", True)
collect(b"identity", True)
