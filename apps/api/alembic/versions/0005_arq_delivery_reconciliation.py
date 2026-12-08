"""Track when committed ARQ deliveries should be checked in Redis."""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TABLE = "jobs"
COLUMN = "arq_reconcile_after"
INDEX = "ix_jobs_arq_reconcile_after"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # The baseline uses live metadata and may already have created this column and index.
    if not any(column["name"] == COLUMN for column in inspector.get_columns(TABLE)):
        op.add_column(TABLE, sa.Column(COLUMN, sa.DateTime(timezone=True), nullable=True))
    if not any(index["name"] == INDEX for index in inspector.get_indexes(TABLE)):
        op.create_index(INDEX, TABLE, [COLUMN])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, COLUMN)
