"""Add webhook delivery and payload retention state.

Revision ID: 0014_delivery_observability
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_delivery_observability"
down_revision = "0013_model_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("webhook_secret_encrypted", sa.LargeBinary()))
    op.add_column("tenants", sa.Column("webhook_secret_last4", sa.String(4)))
    op.add_column("tenants", sa.Column("webhook_secret_updated_at", sa.DateTime(timezone=True)))
    op.add_column("runs", sa.Column("traceparent", sa.String(128)))
    op.add_column("runs", sa.Column("payload_purged_at", sa.DateTime(timezone=True)))
    op.alter_column(
        "runs", "input", existing_type=postgresql.JSONB(astext_type=sa.Text()), nullable=True
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("encrypted_secret", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(256)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("run_id", "generation", name="uq_webhook_deliveries_run_generation"),
        sa.UniqueConstraint("event_id", name="uq_webhook_deliveries_event_id"),
    )
    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["status", "next_attempt_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_webhook_deliveries_due", table_name="webhook_deliveries")
    op.drop_table("webhook_deliveries")
    op.alter_column(
        "runs",
        "input",
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        nullable=False,
    )
    op.drop_column("runs", "payload_purged_at")
    op.drop_column("runs", "traceparent")
    op.drop_column("tenants", "webhook_secret_updated_at")
    op.drop_column("tenants", "webhook_secret_last4")
    op.drop_column("tenants", "webhook_secret_encrypted")
