"""Bind external accounts to one organization and an immutable issuer and subject."""

import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

COLUMNS = {
    "directory_org_id": sa.Uuid(),
    "directory_issuer": sa.String(512),
    "directory_subject": sa.String(255),
    "directory_removed_at": sa.DateTime(timezone=True),
}
INDEX = "uq_users_directory_subject"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {col["name"] for col in inspector.get_columns("users")}
    for name, kind in COLUMNS.items():
        if name not in existing:
            op.add_column("users", sa.Column(name, kind, nullable=True))
    if not any(index["name"] == INDEX for index in inspector.get_indexes("users")):
        op.create_index(INDEX, "users", ["directory_issuer", "directory_subject"], unique=True)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT COUNT(*) FROM users WHERE directory_org_id IS NOT NULL")
    ):
        raise RuntimeError("Migrate directory identities before removing their bindings")
    op.drop_index(INDEX, table_name="users")
    for name in COLUMNS:
        op.drop_column("users", name)
