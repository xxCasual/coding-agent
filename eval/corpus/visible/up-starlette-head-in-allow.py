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


def test_requested_behavior():
    r = TestClient(app).post("/text")
    assert r.status_code == 405
    assert {name.strip() for name in r.headers["allow"].split(",")} == {"GET","HEAD"}
