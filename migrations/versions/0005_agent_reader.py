"""Read-only role and views for the agent, and a log of its runs."""

from migrations.sqlfile import run_sql

revision = "0005_agent_reader"
down_revision = "0004_postings_time_brin"


def upgrade() -> None:
    run_sql("0005_agent_reader.up.sql")


def downgrade() -> None:
    run_sql("0005_agent_reader.down.sql")
