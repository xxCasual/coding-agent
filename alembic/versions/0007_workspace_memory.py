"""Persist scoped workspace memories."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007_workspace_memory"
down_revision = "0006_run_orchestration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_memories",
        sa.Column("workspace_id", sa.String(128), primary_key=True),
        sa.Column("memory_id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(64), sa.ForeignKey("sessions.session_id")),
        sa.Column("record", JSONB(), nullable=False),
    )
    op.create_index("ix_workspace_memories_session_id", "workspace_memories", ["session_id"])


def downgrade() -> None:
    op.drop_table("workspace_memories")
