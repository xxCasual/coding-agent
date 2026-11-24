from datetime import datetime, timedelta
from sqlalchemy.dialects import postgresql
from sqlmodel import Field, SQLModel
from sqlmodel.sql.sqltypes import UTCDateTime

class TimeEntry(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    created: datetime

def check(delta, reverse=False, subtract=False):
    column = TimeEntry.__table__.c.created
    expression = delta + column if reverse else (column - delta if subtract else column + delta)
    assert isinstance(expression.type, UTCDateTime)
    dialect = postgresql.dialect()
    argument = expression.left if reverse else expression.right
    processor = argument.type.dialect_impl(dialect).bind_processor(dialect)
    assert (processor(argument.value) if processor else argument.value) == delta


def test_requested_behavior():
    check(timedelta(seconds=45))
