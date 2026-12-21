"""Add provider retry scheduling, dead letters, and BYOK credentials.

Revision ID: 0012_provider_retries
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_provider_retries"
down_revision = "0011_budget_billing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))
    op.add_column(
        "runs",
        sa.Column("dead_lettered", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "runs", sa.Column("replay_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("runs", sa.Column("last_replay_key", sa.String(255)))
    op.create_table(
        "provider_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("encrypted_secret", sa.LargeBinary(), nullable=False),
        sa.Column("key_last4", sa.String(4), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "tenant_id", "provider", name="uq_provider_credentials_tenant_provider"
        ),
    )
    op.create_index("ix_provider_credentials_tenant", "provider_credentials", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_provider_credentials_tenant", table_name="provider_credentials")
    op.drop_table("provider_credentials")
    op.drop_column("runs", "replay_count")
    op.drop_column("runs", "last_replay_key")
    op.drop_column("runs", "dead_lettered")
    op.drop_column("runs", "next_attempt_at")
