import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from fastapi import APIRouter, FastAPI, routing
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

def check(nested):
    builds = []

    class CountingRoute(routing.APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()
            builds.append(handler)
            name = str(len(builds))
            async def wrapper(request):
                response = await handler(request)
                response.headers["x-fixture-handler"] = name
                return response
            return wrapper

    routes = APIRouter(route_class=CountingRoute)
    @routes.get("/{value}")
    def read(value: str):
        return value

    app = FastAPI()
    if nested:
        parent = APIRouter()
        parent.include_router(routes, prefix="/json")
        parent.include_router(routes, prefix="/text", default_response_class=PlainTextResponse)
        app.include_router(parent)
    else:
        app.include_router(routes, prefix="/json")
    with TestClient(app) as client:
        first = client.get("/json/a")
        handler = first.headers["x-fixture-handler"]
        text_id = None
        if nested:
            text = client.get("/text/a")
            assert text.text == "a"
            text_id = text.headers["x-fixture-handler"]
            assert handler != text_id
        original = len(builds)
        for value in ("b","c","d"):
            current = client.get("/json/" + value)
            assert current.json() == value and current.headers["x-fixture-handler"] == handler
            if nested:
                current_text = client.get("/text/" + value)
                assert current_text.text == value and current_text.headers["x-fixture-handler"] == text_id
        assert len(builds) == original

check(True)
