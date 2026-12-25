"""Money tracing, cases and logged tool calls."""

from migrations.sqlfile import run_sql

revision = "0007_investigations"
down_revision = "0006_agent_limits"


def upgrade() -> None:
    run_sql("0007_investigations.up.sql")


def downgrade() -> None:
    run_sql("0007_investigations.down.sql")
