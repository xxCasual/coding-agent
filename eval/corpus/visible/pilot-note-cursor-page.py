from api import app
from fastapi.testclient import TestClient

def test_first_page_has_a_cursor():
    client = TestClient(app)
    headers = {"X-User-Id": "dev-reader"}
    for title in ("one", "two", "three"):
        assert client.post("/notes", headers=headers, json={"title": title}).status_code == 201
    page = client.get("/note-pages", headers=headers).json()
    assert [row["title"] for row in page["items"]] == ["one", "two"]
    assert page["next_after"] == int(page["items"][-1]["id"])
