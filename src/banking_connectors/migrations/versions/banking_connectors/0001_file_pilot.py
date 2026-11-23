"""Create private file-pilot storage."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "banking_connectors__source_account",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("company_uid", sa.Uuid(), nullable=False),
        sa.Column("adapter_key", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("masked_label", sa.String(128), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.UniqueConstraint("environment_uid", "installation_uid", "adapter_key", "fingerprint"),
    )
    op.create_table(
        "banking_connectors__source_connection",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column(
            "source_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__source_account.uid"),
            nullable=False,
        ),
        sa.Column("actor_uid", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("binding_generation", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("open_request_uid", sa.Uuid(), nullable=False),
        sa.Column("close_request_uid", sa.Uuid(), nullable=True),
        sa.Column("destination_uid", sa.Uuid(), nullable=False),
        sa.Column("destination_origin", sa.String(250), nullable=True),
        sa.UniqueConstraint("source_uid", "actor_uid"),
    )
    op.create_index(
        "ix_banking_connectors_source_connection_source",
        "banking_connectors__source_connection",
        ["source_uid"],
    )
    op.create_table(
        "banking_connectors__statement_import",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column(
            "source_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__source_account.uid"),
            nullable=False,
        ),
        sa.Column("created_by_uid", sa.Uuid(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("adapter_key", sa.String(64), nullable=False),
        sa.Column("account_validation", sa.String(24), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("attempt_uid", sa.Uuid(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purge_after", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_uid", "sha256"),
    )
    op.create_index(
        "ix_banking_connectors_statement_import_source",
        "banking_connectors__statement_import",
        ["source_uid"],
    )
    op.create_table(
        "banking_connectors__statement_entry",
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.Column(
            "statement_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__statement_import.uid"),
            nullable=False,
        ),
        sa.Column("row_locator", sa.Integer(), nullable=False),
        sa.Column("evidence_sha256", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("statement_uid", "row_locator"),
    )
    op.create_index(
        "ix_banking_connectors_statement_entry_statement",
        "banking_connectors__statement_entry",
        ["statement_uid"],
    )


def downgrade():
    raise RuntimeError("Banking history requires a forward migration")
