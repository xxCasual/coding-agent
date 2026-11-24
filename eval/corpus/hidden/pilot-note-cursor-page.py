import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from api import app
from fastapi.testclient import TestClient

client = TestClient(app)
author = {"X-User-Id": "hidden-author"}
other = {"X-User-Id": "hidden-other"}
for number in range(12):
    assert client.post("/notes", headers=other, json={"title": "other"}).status_code == 201
    assert client.post("/notes", headers=author, json={"title": str(number)}).status_code == 201
cursor = 0
orders = []
for _ in range(4):
    response = client.get("/note-pages", headers=author, params={"limit": 3, "after": cursor})
    assert response.status_code == 200, response.text
    page = response.json()
    assert len(page["items"]) == 3
    assert all(row["user_id"] == "hidden-author" for row in page["items"])
    orders.extend(int(row["title"]) for row in page["items"])
    cursor = page["next_after"]
assert orders == list(range(12)) and cursor is None
assert client.get("/note-pages", headers=author, params={"after": 100}).json() == {"items": [], "next_after": None}
assert client.get("/note-pages", headers=author, params={"limit": 0}).status_code == 422
assert client.get("/note-pages").status_code == 401
