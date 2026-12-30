"""Large demo bank payments wait for staff to approve or block them."""

from migrations.sqlfile import run_sql

revision = "0012_held_payments"
down_revision = "0011_demo_bank"


def upgrade() -> None:
    run_sql("0012_held_payments.up.sql")


def downgrade() -> None:
    run_sql("0012_held_payments.down.sql")
