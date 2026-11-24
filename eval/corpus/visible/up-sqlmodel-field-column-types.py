from sqlalchemy import CheckConstraint, Integer, String
from sqlmodel import Field, SQLModel

def rejects_duplicate_type():
    try:
        Field(sa_column_kwargs={"type_": Integer})
    except RuntimeError as error:
        assert "sa_type" in str(error)
    else:
        raise AssertionError("Field accepted a second type source")


def test_requested_behavior():
    rejects_duplicate_type()
