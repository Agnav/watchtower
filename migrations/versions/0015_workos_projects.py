"""Add WorkOS organizations and project ownership."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_workos_projects"
down_revision = "0014_delivery_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("workos_org_id", sa.String(64)))
    op.add_column("tenants", sa.Column("created_by_user_id", sa.String(64)))
    op.execute(
        "UPDATE tenants SET workos_org_id = 'legacy-' || id::text, "
        "created_by_user_id = 'legacy-unowned' "
        "WHERE workos_org_id IS NULL OR created_by_user_id IS NULL"
    )
    op.alter_column("tenants", "workos_org_id", nullable=False)
    op.alter_column("tenants", "created_by_user_id", nullable=False)
    op.create_unique_constraint("uq_tenants_workos_org_id", "tenants", ["workos_org_id"])
    op.create_table(
        "projects",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("monthly_budget_micros", sa.BigInteger()),
        sa.Column("submission_rate_limit", sa.Integer(), server_default="60", nullable=False),
        sa.Column("submission_rate_window_s", sa.Integer(), server_default="60", nullable=False),
        sa.Column("max_concurrent_runs", sa.Integer(), server_default="10", nullable=False),
        sa.Column("webhook_secret_encrypted", sa.LargeBinary()),
        sa.Column("webhook_secret_last4", sa.String(4)),
        sa.Column("webhook_secret_updated_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "name", name="uq_projects_tenant_name"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_projects_id_tenant"),
    )
    op.execute(
        "INSERT INTO projects (id, tenant_id, name) "
        "SELECT gen_random_uuid(), id, 'Default' FROM tenants"
    )
    for table in ("agents", "api_keys", "runs", "tools"):
        op.add_column(table, sa.Column("project_id", postgresql.UUID(as_uuid=True)))
        op.execute(
            f"UPDATE {table} SET project_id = projects.id FROM projects "
            f"WHERE projects.tenant_id = {table}.tenant_id AND projects.name = 'Default'"
        )
        op.alter_column(table, "project_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_project_tenant",
            table,
            "projects",
            ["project_id", "tenant_id"],
            ["id", "tenant_id"],
        )
    op.drop_constraint("uq_agents_tenant_name", "agents", type_="unique")
    op.create_unique_constraint("uq_agents_project_name", "agents", ["project_id", "name"])
    op.drop_constraint("uq_tools_tenant_name", "tools", type_="unique")
    op.create_unique_constraint("uq_tools_project_name", "tools", ["project_id", "name"])
    op.drop_constraint("uq_runs_tenant_idempotency", "runs", type_="unique")
    op.create_unique_constraint(
        "uq_runs_project_idempotency", "runs", ["project_id", "idempotency_key"]
    )
    op.add_column(
        "api_keys", sa.Column("name", sa.String(128), server_default="Default", nullable=False)
    )
    op.add_column("api_keys", sa.Column("created_by_user_id", sa.String(64)))
    op.add_column("api_keys", sa.Column("last_used_at", sa.DateTime(timezone=True)))
    op.add_column("model_attempts", sa.Column("project_id", postgresql.UUID(as_uuid=True)))
    op.execute(
        "UPDATE model_attempts SET project_id = runs.project_id "
        "FROM runs WHERE runs.id = model_attempts.run_id"
    )
    op.alter_column("model_attempts", "project_id", nullable=False)
    op.create_foreign_key(
        "fk_model_attempts_project_tenant",
        "model_attempts",
        "projects",
        ["project_id", "tenant_id"],
        ["id", "tenant_id"],
    )
    op.add_column(
        "ledger_entries",
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
        ),
    )
    op.execute(
        "UPDATE ledger_entries SET project_id = runs.project_id "
        "FROM runs WHERE runs.id = ledger_entries.run_id"
    )
    op.create_table(
        "member_access",
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("workos_user_id", sa.String(64), primary_key=True),
        sa.Column("scope", sa.String(32), nullable=False, server_default="all_projects"),
    )
    op.create_table(
        "project_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("workos_user_id", sa.String(64), nullable=False),
        sa.UniqueConstraint("project_id", "workos_user_id"),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("target", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "onboarding_locks",
        sa.Column("workos_user_id", sa.String(64), primary_key=True),
    )
    op.create_table(
        "invitation_access",
        sa.Column("workos_invitation_id", sa.String(64), primary_key=True),
        sa.Column(
            "tenant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(32), nullable=False),
        sa.Column("project_ids", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("invitation_access")
    op.drop_table("onboarding_locks")
    op.drop_table("audit_log")
    op.drop_table("project_members")
    op.drop_table("member_access")
    op.drop_column("ledger_entries", "project_id")
    op.drop_constraint("fk_model_attempts_project_tenant", "model_attempts", type_="foreignkey")
    op.drop_column("model_attempts", "project_id")
    for table, constraint in (
        ("runs", "uq_runs_project_idempotency"),
        ("tools", "uq_tools_project_name"),
        ("agents", "uq_agents_project_name"),
    ):
        op.drop_constraint(constraint, table, type_="unique")
    op.create_unique_constraint(
        "uq_runs_tenant_idempotency", "runs", ["tenant_id", "idempotency_key"]
    )
    op.create_unique_constraint("uq_tools_tenant_name", "tools", ["tenant_id", "name"])
    op.create_unique_constraint("uq_agents_tenant_name", "agents", ["tenant_id", "name"])
    for table in ("agents", "api_keys", "runs", "tools"):
        op.drop_constraint(f"fk_{table}_project_tenant", table, type_="foreignkey")
        op.drop_column(table, "project_id")
    op.drop_column("api_keys", "last_used_at")
    op.drop_column("api_keys", "created_by_user_id")
    op.drop_column("api_keys", "name")
    op.drop_table("projects")
    op.drop_constraint("uq_tenants_workos_org_id", "tenants", type_="unique")
    op.drop_column("tenants", "created_by_user_id")
    op.drop_column("tenants", "workos_org_id")
