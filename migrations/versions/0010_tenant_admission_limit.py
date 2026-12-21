"""Add tenant active-run admission limit.

Revision ID: 0010_tenant_admission_limit
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_tenant_admission_limit"
down_revision = "0009_run_cancellation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("max_concurrent_runs", sa.Integer(), server_default="10", nullable=False),
    )
    op.create_check_constraint(
        "ck_tenants_max_concurrent_runs_positive",
        "tenants",
        "max_concurrent_runs > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_tenants_max_concurrent_runs_positive",
        "tenants",
        type_="check",
    )
    op.drop_column("tenants", "max_concurrent_runs")
