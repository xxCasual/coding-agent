def test_requested_behavior():
    from app import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    r = client.post("/items", json={"name":"x","quantity":1,"priority":"middle"})
    assert r.status_code == 422
