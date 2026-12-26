"""Finished answers the public demo can reuse."""

from migrations.sqlfile import run_sql

revision = "0010_saved_answers"
down_revision = "0009_outbox"


def upgrade() -> None:
    run_sql("0010_saved_answers.up.sql")


def downgrade() -> None:
    run_sql("0010_saved_answers.down.sql")
