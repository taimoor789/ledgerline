"""The demo bank: visitors, their practice customers, and names for account numbers."""

from migrations.sqlfile import run_sql

revision = "0011_demo_bank"
down_revision = "0010_saved_answers"


def upgrade() -> None:
    run_sql("0011_demo_bank.up.sql")


def downgrade() -> None:
    run_sql("0011_demo_bank.down.sql")
