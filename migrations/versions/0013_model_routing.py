"""Store attempt errors for model routing and fallback decisions.

Revision ID: 0013_model_routing
"""

import sqlalchemy as sa
from alembic import op

revision = "0013_model_routing"
down_revision = "0012_provider_retries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_attempts", sa.Column("error_class", sa.String(32)))


def downgrade() -> None:
    op.drop_column("model_attempts", "error_class")
