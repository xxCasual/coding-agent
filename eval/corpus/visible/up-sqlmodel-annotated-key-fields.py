from __future__ import annotations

from typing import Annotated

from sqlmodel import Field, SQLModel


def test_requested_behavior():
    class Collection(SQLModel, table=True):
        id: Annotated[int | None, Field(primary_key=True)] = None

    assert Collection.__table__.c.id.primary_key
