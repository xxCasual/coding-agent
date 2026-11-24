from app import app
from fastapi.testclient import TestClient

def test_created_item_returns_integer_quantity():
    response = TestClient(app).post("/items", json={"name": "paper", "quantity": 3})
    assert response.status_code == 201
    assert response.json()["quantity"] == 3
