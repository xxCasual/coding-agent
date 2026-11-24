def test_requested_behavior():
    from api import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    assert client.post("/notes",json={"title":""},headers={"x-user-id":"writer"}).status_code == 422
