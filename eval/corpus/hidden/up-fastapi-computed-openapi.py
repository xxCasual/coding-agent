import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from fastapi import FastAPI
from pydantic import BaseModel, computed_field

def check(nested_list):
    class Row(BaseModel):
        code: str

        @computed_field
        @property
        def display(self) -> str:
            return self.code.upper()

    class Envelope(BaseModel):
        item: list[Row] if nested_list else Row

    class Plain(BaseModel):
        value: int

    app = FastAPI(separate_input_output_schemas=False)

    @app.post("/")
    def save(record: Envelope) -> Envelope:
        return record

    @app.post("/plain")
    def save_plain(record: Plain) -> Plain:
        return record

    schema = app.openapi()
    components = schema["components"]["schemas"]
    assert "display" not in components["Row-Input"]["properties"]
    assert components["Row-Output"]["properties"]["display"]["readOnly"] is True
    operation = schema["paths"]["/"]["post"]
    input_ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    output_ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert input_ref != output_ref
    assert "Plain" in components
    assert "Plain-Input" not in components and "Plain-Output" not in components

check(True)
check(False)
