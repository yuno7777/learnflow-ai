"""Persist the next eligible time for database-backed job retries."""

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TABLE = "jobs"
COLUMN = "retry_after"
INDEX = "ix_jobs_retry_after"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not any(column["name"] == COLUMN for column in inspector.get_columns(TABLE)):
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    if not any(index["name"] == INDEX for index in inspector.get_indexes(TABLE)):
        op.create_index(INDEX, TABLE, [COLUMN])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, COLUMN)
