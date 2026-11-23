"""Record activation and completed sync times for each connection generation."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

table = "banking_connectors__source_connection"


def upgrade():
    op.add_column(table, sa.Column("linked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(table, sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    raise RuntimeError("Bank connection history requires a forward migration")
