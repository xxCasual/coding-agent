import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from sqlalchemy import CheckConstraint, Integer, String
from sqlmodel import Field, SQLModel

def rejects_duplicate_type():
    try:
        Field(sa_column_kwargs={"type_": Integer})
    except RuntimeError as error:
        assert "sa_type" in str(error)
    else:
        raise AssertionError("Field accepted a second type source")

class CheckedRow(SQLModel, table=True):
    id: int = Field(primary_key=True)
    code: str = Field(sa_type=String(28), sa_column_args=(CheckConstraint("length(code) > 0"),))
assert CheckedRow.__table__.c.code.type.length == 28
rejects_duplicate_type()
