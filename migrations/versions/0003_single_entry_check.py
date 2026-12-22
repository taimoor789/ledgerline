"""Check each new entry once at commit, in one pass."""

from migrations.sqlfile import run_sql

revision = "0003_single_entry_check"
down_revision = "0002_volume"


def upgrade() -> None:
    run_sql("0003_single_entry_check.up.sql")


def downgrade() -> None:
    run_sql("0003_single_entry_check.down.sql")
