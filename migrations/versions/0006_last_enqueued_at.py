"""Track last queue publication for sweeper recovery.

Revision ID: 0006_last_enqueued_at
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_last_enqueued_at"
down_revision = "0005_run_deadlines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("last_enqueued_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("runs", "last_enqueued_at")
