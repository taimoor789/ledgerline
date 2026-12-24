"""Spending and question limits for the agent."""

from migrations.sqlfile import run_sql

revision = "0006_agent_limits"
down_revision = "0005_agent_reader"


def upgrade() -> None:
    run_sql("0006_agent_limits.up.sql")


def downgrade() -> None:
    run_sql("0006_agent_limits.down.sql")
