"""Add opt-in Run configuration and its orchestration journal."""
from alembic import op
from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_run_orchestration"
down_revision = "0005_run_task_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", Column("orchestration", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "orchestration")
