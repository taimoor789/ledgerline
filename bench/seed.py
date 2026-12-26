"""Reset the ledger and seed funded accounts in one balanced entry."""

import asyncpg

TABLES = "accounts, journal_entries, postings, account_balances, idempotency_keys, audit_log"


async def reset_and_seed(conn: asyncpg.Connection, accounts: int, balance: int) -> int:
    """Return the first customer account id. The world account is id 1."""
    tables = ", ".join(f"ledger.{t.strip()}" for t in TABLES.split(","))
    async with conn.transaction():
        await conn.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
        # Event ids keep counting up: the reporter would skip a reused one as a repeat.
        await conn.execute("TRUNCATE ledger.outbox_events CONTINUE IDENTITY")
        await conn.execute(
            """
            INSERT INTO ledger.accounts (external_ref, type, currency, allow_negative)
            VALUES ('world', 'equity', 'USD', true)
            """
        )
        await conn.execute(
            """
            INSERT INTO ledger.accounts (external_ref, type, currency)
            SELECT 'c' || g, 'liability', 'USD' FROM generate_series(1, $1) g
            """,
            accounts,
        )
        entry_id = await conn.fetchval(
            "INSERT INTO ledger.journal_entries (memo, effective_at)"
            " VALUES ('seed', now()) RETURNING id"
        )
        # Debit-positive: world is debited n*balance, each customer is credited balance.
        await conn.execute(
            """
            INSERT INTO ledger.postings (entry_id, account_id, amount, currency, effective_at)
            SELECT $1, id, CASE WHEN id = 1 THEN $2::bigint * $3 ELSE -$3 END, 'USD', now()
            FROM ledger.accounts
            """,
            entry_id,
            accounts,
            balance,
        )
        await conn.execute(
            """
            INSERT INTO ledger.account_balances (account_id, balance, updated_at)
            SELECT id, CASE WHEN id = 1 THEN $1::bigint * $2 ELSE -$2 END, now()
            FROM ledger.accounts
            """,
            accounts,
            balance,
        )
    return 2
