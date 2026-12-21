"""Index API key prefixes used for credential lookup.

Revision ID: 0002_api_key_prefix_index
"""

from alembic import op

revision = "0002_api_key_prefix_index"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_api_keys_key_prefix", "api_keys", ["key_prefix"])


def downgrade() -> None:
    op.drop_index("ix_api_keys_key_prefix", table_name="api_keys")
