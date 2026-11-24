def test_requested_behavior():
    from app import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    client.post("/items",json={"name":"named","quantity":1})
    assert client.get("/items",params={"name":"other"}).json() == {"items":[]}
