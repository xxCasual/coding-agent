import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from pydantic import BaseModel
from fastapi.encoders import jsonable_encoder

class Part(BaseModel):
    label: str
    count: int = 3

item = Part(label="hidden")
assert jsonable_encoder({"parts":[item]}, exclude_defaults=True) == {"parts":[{"label":"hidden"}]}
assert jsonable_encoder({"parts":[item]}) == {"parts":[{"label":"hidden","count":3}]}
