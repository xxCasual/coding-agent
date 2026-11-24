from fastapi.testclient import TestClient
from api import app

def fixture():
    client = TestClient(app)
    headers = {"x-user-id":"writer"}
    created = client.post("/notes", json={"title":"initial"}, headers=headers)
    return client, headers, "/notes/" + created.json()["id"]


def test_requested_behavior():
    client, headers, path = fixture()
    response = client.patch(path, json={"title":"edited","body":"one","revision":1}, headers=headers)
    assert response.status_code == 200 and response.json()["revision"] == 2
