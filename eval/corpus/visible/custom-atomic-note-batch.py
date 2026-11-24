from fastapi.testclient import TestClient
from api import app

def client():
    return TestClient(app, raise_server_exceptions=False)


def test_requested_behavior():
    headers = {"x-user-id":"batch-user"}
    response = client().post("/notes/batch", json=[{"title":"one"},{"title":"two"}], headers=headers)
    assert response.status_code == 201 and [row["title"] for row in response.json()] == ["one","two"]
