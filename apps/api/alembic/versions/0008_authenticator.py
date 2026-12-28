"""Add encrypted authenticator state and session invalidation."""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

COLUMNS = {
    "users": {
        "mfa_state": sa.Text(),
        "mfa_window": sa.Integer(),
        "mfa_attempts": sa.Integer(),
        "session_version": sa.String(32),
    },
    "refresh_tokens": {"session_version": sa.String(32)},
}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        existing = {col["name"] for col in sa.inspect(op.get_bind()).get_columns(table)}
        for name, kind in columns.items():
            if name not in existing:
                op.add_column(table, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM users WHERE mfa_state IS NOT NULL")):
        raise RuntimeError("Disable enrolled authenticators before removing MFA support")
    op.execute("UPDATE refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE revoked_at IS NULL")
    for table, columns in reversed(COLUMNS.items()):
        for name in columns:
            op.drop_column(table, name)
