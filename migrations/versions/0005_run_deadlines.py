"""Add run deadlines.

Revision ID: 0005_run_deadlines
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_run_deadlines"
down_revision = "0004_durable_model_step"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
    )
    runs_table = sa.table(
        "runs",
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("deadline_at", sa.DateTime(timezone=True)),
    )
    op.get_bind().execute(
        sa.update(runs_table)
        .where(runs_table.c.deadline_at.is_(None))
        .values(
            deadline_at=runs_table.c.created_at
            + sa.func.make_interval(0, 0, 0, 0, 0, 0, 120)
        )
    )
    op.alter_column("runs", "deadline_at", nullable=False)


def downgrade() -> None:
    op.drop_column("runs", "deadline_at")
