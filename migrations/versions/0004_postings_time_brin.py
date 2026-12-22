"""BRIN index on posting time."""

from migrations.sqlfile import run_sql

revision = "0004_postings_time_brin"
down_revision = "0003_single_entry_check"


def upgrade() -> None:
    run_sql("0004_postings_time_brin.up.sql")


def downgrade() -> None:
    run_sql("0004_postings_time_brin.down.sql")
