"""Bank statements and reconciliation results."""

from migrations.sqlfile import run_sql

revision = "0008_reconciliation"
down_revision = "0007_investigations"


def upgrade() -> None:
    run_sql("0008_reconciliation.up.sql")


def downgrade() -> None:
    run_sql("0008_reconciliation.down.sql")
