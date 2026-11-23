"""Persist per-account schedules and the logical window of each scheduled read."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    table = "banking_connectors__source_connection"
    for name, kind in [
        ("sync_plan", sa.JSON(none_as_null=True)),
        ("sync_revision", sa.Uuid()),
        ("sync_start", sa.DateTime(timezone=True)),
        ("sync_due", sa.DateTime(timezone=True)),
        ("sync_retry", sa.DateTime(timezone=True)),
        ("sync_issue", sa.String(24)),
        ("last_window", sa.JSON(none_as_null=True)),
    ]:
        op.add_column(table, sa.Column(name, kind, nullable=True))
    op.create_index("ix_banking_schedule_due", table, ["sync_due"])
    for name in ("window_start", "window_end"):
        op.add_column(
            "banking_connectors__provider_run",
            sa.Column(name, sa.DateTime(timezone=True), nullable=True),
        )


def downgrade():
    raise RuntimeError("Banking schedules require a forward migration")
