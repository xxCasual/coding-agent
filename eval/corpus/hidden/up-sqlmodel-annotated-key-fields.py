from __future__ import annotations

import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from typing import Annotated
from sqlmodel import Field, SQLModel

class Collection(SQLModel, table=True):
    id: Annotated[int | None, Field(primary_key=True)] = None

class Entry(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    collection_id: Annotated[int, "column tag"] = Field(foreign_key="collection.id", ondelete="CASCADE")

assert Collection.__table__.c.id.primary_key
column = Entry.__table__.c.collection_id
assert column.nullable is False
foreign_key, = column.foreign_keys
assert foreign_key.ondelete == "CASCADE"
