"""Keep provider failure evidence and serialize authorization starts."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

table = "banking_connectors__provider_authorization"


def upgrade():
    op.add_column(table, sa.Column("provider_failure", sa.JSON(), nullable=True))
    op.add_column(table, sa.Column("start_lease_until", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    raise RuntimeError("Bank authorization outcomes require a forward migration")
