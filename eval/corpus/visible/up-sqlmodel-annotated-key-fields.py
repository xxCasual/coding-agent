from __future__ import annotations
from typing import Annotated
from sqlmodel import Field, SQLModel

class Collection(SQLModel, table=True):
    id: Annotated[int | None, Field(primary_key=True)] = None

class Entry(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    collection_id: Annotated[int, "column tag"] = Field(foreign_key="collection.id", ondelete="CASCADE")


def test_requested_behavior():
    assert Collection.__table__.c.id.primary_key
