def test_requested_behavior():
    from app import app
    from fastapi.testclient import TestClient
    client = TestClient(app)
    item = client.post("/items",json={"name":"remove","quantity":3}).json()
    assert client.delete(f"/items/{item['id']}").content == b""
    assert client.delete("/items/unknown").status_code == 404
