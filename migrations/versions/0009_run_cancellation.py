"""Add persisted run cancellation requests.

Revision ID: 0009_run_cancellation
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_run_cancellation"
down_revision = "0008_m2_agents_run_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("runs", "cancel_requested")
