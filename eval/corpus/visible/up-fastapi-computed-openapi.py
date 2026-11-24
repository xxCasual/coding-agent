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

    app = FastAPI(separate_input_output_schemas=False)

    @app.post("/")
    def save(record: Envelope) -> Envelope:
        return record

    schema = app.openapi()
    components = schema["components"]["schemas"]
    assert "display" not in components["Row-Input"]["properties"]
    assert components["Row-Output"]["properties"]["display"]["readOnly"] is True
    operation = schema["paths"]["/"]["post"]
    input_ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    output_ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert input_ref != output_ref


def test_requested_behavior():
    check(False)
