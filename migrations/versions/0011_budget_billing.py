"""Add model pricing, budget exposure, attempt accounting, and credit ledger.

Revision ID: 0011_budget_billing
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_budget_billing"
down_revision = "0010_tenant_admission_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("monthly_budget_micros", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        "ck_tenants_monthly_budget_nonnegative",
        "tenants",
        "monthly_budget_micros IS NULL OR monthly_budget_micros >= 0",
    )
    op.create_table(
        "model_prices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("tier", sa.String(64), nullable=False, server_default="default"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_micros_per_1k", sa.BigInteger(), nullable=False),
        sa.Column("output_micros_per_1k", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("provider", "model", name="uq_model_prices_provider_model"),
        sa.CheckConstraint("input_micros_per_1k >= 0", name="ck_model_price_input_nonnegative"),
        sa.CheckConstraint("output_micros_per_1k >= 0", name="ck_model_price_output_nonnegative"),
    )
    op.create_index("ix_model_prices_tier_order", "model_prices", ["tier", "priority"])
    op.create_table(
        "model_attempts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "step_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("steps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("key_source", sa.String(16), nullable=False),
        sa.Column("input_micros_per_1k", sa.BigInteger(), nullable=False),
        sa.Column("output_micros_per_1k", sa.BigInteger(), nullable=False),
        sa.Column("markup_bps", sa.Integer(), nullable=False),
        sa.Column("platform_fee_micros", sa.BigInteger(), nullable=False),
        sa.Column("reserved_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("budget_exposure_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("provider_cost_micros", sa.BigInteger(), nullable=True),
        sa.Column("markup_micros", sa.BigInteger(), nullable=True),
        sa.Column("fee_micros", sa.BigInteger(), nullable=True),
        sa.Column("billed_micros", sa.BigInteger(), nullable=True),
        sa.Column("usage_known", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("bound_exceeded", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("step_id", "attempt", name="uq_model_attempts_step_attempt"),
    )
    op.create_index(
        "ix_model_attempts_tenant_started", "model_attempts", ["tenant_id", "started_at"]
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "step_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("steps.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "attempt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_attempts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount_micros", sa.BigInteger(), nullable=False),
        sa.Column("balance_before", sa.BigInteger(), nullable=False),
        sa.Column("balance_after", sa.BigInteger(), nullable=False),
        sa.Column(
            "details", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("attempt_id", "kind", name="uq_ledger_attempt_kind"),
    )
    op.create_index("ix_ledger_tenant_created", "ledger_entries", ["tenant_id", "created_at"])
    op.create_index(
        "uq_ledger_settle_step",
        "ledger_entries",
        ["step_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'settle'"),
    )


def downgrade() -> None:
    op.drop_index("uq_ledger_settle_step", table_name="ledger_entries")
    op.drop_index("ix_ledger_tenant_created", table_name="ledger_entries")
    op.drop_table("ledger_entries")
    op.drop_index("ix_model_attempts_tenant_started", table_name="model_attempts")
    op.drop_table("model_attempts")
    op.drop_index("ix_model_prices_tier_order", table_name="model_prices")
    op.drop_table("model_prices")
    op.drop_constraint("ck_tenants_monthly_budget_nonnegative", "tenants", type_="check")
    op.drop_column("tenants", "monthly_budget_micros")
