"""Currencies, daily postings partitions, statement index, ingest bookkeeping."""

from migrations.sqlfile import run_sql

revision = "0002_volume"
down_revision = "0001_ledger_core"


def upgrade() -> None:
    run_sql("0002_volume.up.sql")


def downgrade() -> None:
    run_sql("0002_volume.down.sql")
