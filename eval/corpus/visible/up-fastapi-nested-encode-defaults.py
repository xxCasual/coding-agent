from pydantic import BaseModel
from fastapi.encoders import jsonable_encoder

class Part(BaseModel):
    label: str
    count: int = 3


def test_requested_behavior():
    item = Part(label="visible")
    assert jsonable_encoder({"part": item}, exclude_defaults=True) == {"part":{"label":"visible"}}
