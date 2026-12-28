"""Bind refresh sessions to a specific membership. Never infer legacy membership."""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("refresh_tokens")
    if not any(col["name"] == "membership_id" for col in columns):
        op.add_column("refresh_tokens", sa.Column("membership_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    # Avoid reactivating sessions under the legacy unscoped refresh behavior.
    op.execute("UPDATE refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE revoked_at IS NULL")
    op.drop_column("refresh_tokens", "membership_id")
