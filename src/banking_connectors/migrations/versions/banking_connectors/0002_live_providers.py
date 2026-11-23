"""Private provider consent, staging and checkpoint tables."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "banking_connectors__provider_credential",
        sa.Column("environment_uid", sa.Uuid(), nullable=False),
        sa.Column("installation_uid", sa.Uuid(), nullable=False),
        sa.Column("company_uid", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=12), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("encrypted_key", sa.String(length=1024), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint(
            "environment_uid", "installation_uid", "company_uid", "provider", "mode"
        ),
    )
    op.create_table(
        "banking_connectors__provider_authorization",
        sa.Column(
            "credential_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_credential.uid"),
            nullable=False,
        ),
        sa.Column("actor_uid", sa.Uuid(), nullable=False),
        sa.Column("request_uid", sa.Uuid(), nullable=False),
        sa.Column("binding_generation", sa.Integer(), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("bank", sa.String(length=128), nullable=False),
        sa.Column("provider_reference", sa.String(length=128), nullable=True),
        sa.Column("encrypted_url", sa.String(length=8192), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("selected", sa.JSON(), nullable=True),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint("credential_uid", "actor_uid", "request_uid"),
    )
    op.create_table(
        "banking_connectors__provider_grant",
        sa.Column(
            "connection_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__source_connection.uid"),
            nullable=False,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column(
            "attempt_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_authorization.uid"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint("connection_uid", "generation"),
        sa.UniqueConstraint("attempt_uid"),
    )
    op.create_table(
        "banking_connectors__provider_run",
        sa.Column(
            "grant_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_grant.uid"),
            nullable=False,
        ),
        sa.Column("request_uid", sa.Uuid(), nullable=False),
        sa.Column("attempt_uid", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_through", sa.Date(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("diagnostics", sa.JSON(), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint("grant_uid", "request_uid"),
    )
    op.create_table(
        "banking_connectors__provider_observation",
        sa.Column(
            "run_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_run.uid"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("identity", sa.String(length=64), nullable=True),
        sa.Column("evidence_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint("run_uid", "position"),
    )
    op.create_table(
        "banking_connectors__provider_checkpoint",
        sa.Column(
            "grant_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_grant.uid"),
            nullable=False,
        ),
        sa.Column(
            "completed_run_uid",
            sa.Uuid(),
            sa.ForeignKey("banking_connectors__provider_run.uid"),
            nullable=False,
        ),
        sa.Column("booked_through", sa.Date(), nullable=False),
        sa.Column("uid", sa.Uuid(), primary_key=True),
        sa.UniqueConstraint("grant_uid"),
    )


def downgrade():
    raise RuntimeError("Bank consent and provenance require a forward migration")
