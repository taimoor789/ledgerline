"""The API role can append, but never rewrite history or switch the invariant off."""

import asyncpg
import pytest

pytestmark = pytest.mark.db

FORBIDDEN = [
    "UPDATE ledger.postings SET amount = 1",
    "UPDATE ledger.journal_entries SET memo = 'x'",
    "UPDATE ledger.accounts SET status = 'open'",
    "UPDATE ledger.audit_log SET actor = 'x'",
    "DELETE FROM ledger.postings",
    "DELETE FROM ledger.journal_entries",
    "DELETE FROM ledger.audit_log",
    "DELETE FROM ledger.idempotency_keys",
    "DELETE FROM ledger.account_balances",
    "TRUNCATE ledger.postings",
    "TRUNCATE ledger.audit_log",
    "ALTER TABLE ledger.postings DISABLE TRIGGER postings_balanced",
    "ALTER TABLE ledger.journal_entries DISABLE TRIGGER entries_balanced",
    "DROP TRIGGER postings_balanced ON ledger.postings",
    "CREATE TABLE ledger.sneaky (id int)",
    "SET session_replication_role = replica",
    "CREATE OR REPLACE FUNCTION ledger.assert_entry_valid(bigint) RETURNS void"
    " LANGUAGE sql AS 'SELECT'",
    "CREATE TABLE ledger.postings_19990101 PARTITION OF ledger.postings"
    " FOR VALUES FROM ('1999-01-01') TO ('1999-01-02')",
    "ALTER TABLE ledger.postings DETACH PARTITION ledger.postings_default",
    "UPDATE ledger.currencies SET exponent = 0",
    "INSERT INTO ledger.currencies VALUES ('XXX', 2)",
    "UPDATE ingest.aml_transactions SET is_laundering = true",
    "UPDATE ingest.files SET sha256 = repeat('0', 64)",
    "DELETE FROM ingest.files",
    "DELETE FROM ingest.opening_balances",
    "UPDATE ledger.agent_runs SET outcome = 'answered'",
    "DELETE FROM ledger.agent_runs",
    "UPDATE ledger.recon_results SET status = 'matched'",
    "DELETE FROM ledger.recon_results",
    "UPDATE ledger.bank_statement_lines SET amount = 1",
    "DELETE FROM ledger.bank_statements",
    "UPDATE ledger.recon_notes SET body = '{}'",
    "REFRESH MATERIALIZED VIEW agent.payments",
    "SELECT * FROM ledger.outbox_events",
    "UPDATE ledger.saved_answers SET body = '{}'",
    "UPDATE ledger.outbox_events SET published_at = now()",
    "DELETE FROM ledger.outbox_events",
    "INSERT INTO reporting.daily_activity VALUES ('2022-09-01', 'USD', 'transfer', 1, 1)",
]


@pytest.mark.parametrize("sql", FORBIDDEN)
async def test_writer_forbidden(pool: asyncpg.Pool, clean: None, sql: str) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await pool.execute(sql)


async def test_everything_owned_by_ledger_owner(admin: asyncpg.Pool) -> None:
    owners = await admin.fetch(
        """
        SELECT c.relname, pg_get_userbyid(c.relowner) AS owner
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('ledger', 'ingest', 'agent', 'reporting')
          AND c.relkind IN ('r', 'p', 'i', 'I', 'S', 'v', 'm')
        """
    )
    assert owners
    assert {r["owner"] for r in owners} == {"ledger_owner"}


async def test_writer_is_not_superuser_or_owner(pool: asyncpg.Pool) -> None:
    row = await pool.fetchrow(
        "SELECT rolsuper, rolcreaterole, rolbypassrls FROM pg_roles WHERE rolname = current_user"
    )
    assert row is not None
    assert not any(row.values())
    assert not await pool.fetchval("SELECT pg_has_role(current_user, 'ledger_owner', 'MEMBER')")


async def test_partitions_made_by_the_writer_belong_to_the_owner(
    pool: asyncpg.Pool, admin: asyncpg.Pool, clean: None
) -> None:
    await pool.execute("SELECT ledger.ensure_postings_partitions('1990-01-01', '1990-01-02')")
    owner = await admin.fetchval(
        "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'postings_19900102'"
    )
    assert owner == "ledger_owner"
    # Idempotent, and bounded so a typo can't create thousands of tables.
    assert (
        await pool.fetchval("SELECT ledger.ensure_postings_partitions('1990-01-01', '1990-01-02')")
        == 0
    )
    with pytest.raises(asyncpg.InvalidParameterValueError):
        await pool.execute("SELECT ledger.ensure_postings_partitions('1990-01-01', '1992-01-01')")
