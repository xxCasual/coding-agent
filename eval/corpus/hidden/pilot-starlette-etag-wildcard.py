import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from pathlib import Path
from tempfile import TemporaryDirectory

from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from starlette.testclient import TestClient

with TemporaryDirectory() as directory:
    (Path(directory) / "nested.txt").write_text("independent")
    client = TestClient(Starlette(routes=[Mount("/", app=StaticFiles(directory=directory))]))
    regular = client.get("/nested.txt")
    assert regular.status_code == 200 and regular.content == b"independent"
    for method in ("GET", "HEAD"):
        response = client.request(method, "/nested.txt", headers={"If-None-Match": " * "})
        assert response.status_code == 304 and not response.content
    assert client.get("/nested.txt", headers={"If-None-Match": regular.headers["etag"]}).status_code == 304
    assert client.get("/nested.txt", headers={"If-None-Match": '"*"'}).status_code == 200
    assert client.get("/missing.txt", headers={"If-None-Match": "*"}).status_code == 404
