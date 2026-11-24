def test_requested_behavior():
    from app import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    assert client.post("/items",json={"name":"x","quantity":1,"priority":"high"}).status_code == 422
    item=client.post("/items",json={"name":"s","quantity":3,"priority":"low"}).json()
    assert item["quantity"] == 3
