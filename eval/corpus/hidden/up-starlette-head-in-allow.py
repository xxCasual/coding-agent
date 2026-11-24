import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from starlette.endpoints import HTTPEndpoint
from starlette.responses import PlainTextResponse
from starlette.routing import Route, Router
from starlette.testclient import TestClient

class TextEndpoint(HTTPEndpoint):
    async def get(self, request):
        return PlainTextResponse("test")

class CreateEndpoint(HTTPEndpoint):
    async def post(self, request):
        return PlainTextResponse("made")

app = Router(routes=[Route("/text", TextEndpoint),Route("/new", CreateEndpoint)])

client = TestClient(app)
assert client.head("/text").status_code == 200
r = client.delete("/text")
assert r.status_code == 405 and "HEAD" in r.headers["allow"]
assert client.get("/new").headers["allow"] == "POST"
