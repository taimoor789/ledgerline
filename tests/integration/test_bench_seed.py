import asyncpg
import pytest

from bench.seed import reset_and_seed
from ledgerline.ledger.consistency import find_violations
from tests.conftest import Db

pytestmark = pytest.mark.db


async def test_seed_is_a_valid_balanced_ledger(db: Db) -> None:
    conn = await asyncpg.connect(db.admin)
    try:
        first = await reset_and_seed(conn, accounts=50, balance=1_000)
        assert first == 2
        assert await conn.fetchval("SELECT count(*) FROM ledger.accounts") == 51
        assert (
            await conn.fetchval(
                "SELECT -balance FROM ledger.account_balances WHERE account_id = $1", first
            )
            == 1_000
        )
        assert await find_violations(conn) == {}
    finally:
        await conn.execute(
            "TRUNCATE ledger.accounts, ledger.journal_entries, ledger.postings,"
            " ledger.account_balances, ledger.idempotency_keys, ledger.audit_log"
            " RESTART IDENTITY CASCADE"
        )
        await conn.close()
