"""Add Banking-owned vendor charges, review, aliases and enrollment."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "banking_connectors__bank_charge",
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column(
            "source_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__source_account.uid"),
            nullable=False,
        ),
        sa.Column("company_uid", sa.Uuid(), nullable=False),
        sa.Column("owner_uid", sa.Uuid(), nullable=False),
        sa.Column("identity_kind", sa.String(24), nullable=False),
        sa.Column("identity_key", sa.String(64), nullable=False),
        sa.Column("evidence_sha256", sa.String(64), nullable=False),
        sa.Column("booking_date", sa.Date(), nullable=False),
        sa.Column("signed_amount", sa.String(40), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("merchant_descriptor", sa.String(250), nullable=False),
        sa.Column("evidence", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("changed_evidence", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("movement_uid", sa.Uuid(), nullable=True),
        sa.Column("movement_version", sa.Integer(), nullable=True),
        sa.Column("merged_into_uid", sa.Uuid(), nullable=True),
        sa.Column("payment_uid", sa.Uuid(), nullable=True),
        sa.Column("remaining", sa.String(40), nullable=True),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("pending", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("uid", sa.Uuid(), primary_key=True, nullable=False),
        sa.UniqueConstraint("source_uid", "identity_kind", "identity_key"),
        sa.UniqueConstraint("movement_uid"),
    )
    op.create_index(
        "ix_banking_charge_queue",
        "banking_connectors__bank_charge",
        ["environment_uid", "owner_uid", "source_uid", "state", "booking_date"],
    )
    op.create_table(
        "banking_connectors__merchant_alias",
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("company_uid", sa.Uuid(), nullable=False),
        sa.Column("feed", sa.String(180), nullable=False),
        sa.Column("descriptor", sa.String(250), nullable=False),
        sa.Column("example", sa.String(250), nullable=False),
        sa.Column("party_uid", sa.Uuid(), nullable=False),
        sa.Column("party_label", sa.String(511), nullable=False),
        sa.Column("actor_uid", sa.Uuid(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True, nullable=False),
        sa.UniqueConstraint(
            "environment_uid", "installation_uid", "company_uid", "feed", "descriptor"
        ),
    )
    op.create_table(
        "banking_connectors__charge_review",
        sa.Column(
            "charge_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__bank_charge.uid"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("context", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("history", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True, nullable=False),
        sa.UniqueConstraint("charge_uid"),
    )
    op.create_table(
        "banking_connectors__charge_enrollment",
        sa.Column(
            "connection_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__source_connection.uid"),
            nullable=False,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("binding_generation", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("mapping_version", sa.Integer(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True, nullable=False),
        sa.UniqueConstraint("connection_uid", "generation", "binding_generation"),
    )


def downgrade():
    op.drop_table("banking_connectors__charge_enrollment")
    op.drop_table("banking_connectors__charge_review")
    op.drop_table("banking_connectors__merchant_alias")
    op.drop_table("banking_connectors__bank_charge")
