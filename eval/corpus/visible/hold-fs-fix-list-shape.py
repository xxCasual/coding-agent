def test_requested_behavior():
    from app import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    assert client.get("/items").json() == {"items": []}
