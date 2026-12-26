"""Outbox events and the report built from them."""

from migrations.sqlfile import run_sql

revision = "0009_outbox"
down_revision = "0008_reconciliation"


def upgrade() -> None:
    run_sql("0009_outbox.up.sql")


def downgrade() -> None:
    run_sql("0009_outbox.down.sql")
