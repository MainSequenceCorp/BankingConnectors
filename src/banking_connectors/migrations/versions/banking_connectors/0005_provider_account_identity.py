"""Keep the account identifier supplied by the provider across consents."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

table = "banking_connectors__source_account"


def upgrade():
    for name, size in (("provider", 64), ("provider_mode", 16), ("provider_bank", 128), ("provider_account_key", 512)):
        op.add_column(table, sa.Column(name, sa.String(size), nullable=True))
    op.create_index(
        "ux_banking_provider_account", table,
        ["environment_uid", "installation_uid", "provider", "provider_mode", "provider_bank", "currency_code", "provider_account_key"],
        unique=True,
    )


def downgrade():
    raise RuntimeError("Bank account identity requires a forward migration")
