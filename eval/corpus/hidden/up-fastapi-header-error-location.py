import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from typing import Annotated
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from pydantic import BaseModel

def error_for(list_value):
    app = FastAPI()

    class Counters(BaseModel):
        x_item_count: list[int] if list_value else int

    @app.get("/")
    def read(headers: Annotated[Counters, Header()]):
        return headers

    headers = [("x-item-count", "2"),("x-item-count","wrong")] if list_value else {"x-item-count":"wrong"}
    response = TestClient(app).get("/", headers=headers)
    assert response.status_code == 422
    return response.json()["detail"][0]["loc"]

assert error_for(True) == ["header","x-item-count",1]
assert error_for(False) == ["header","x-item-count"]
