"""Concurrent writers under each strategy: no overdraft, no deadlock, no lost update."""

import asyncio
from collections import Counter

import asyncpg
import httpx
import pytest

from ledgerline.api.app import create_app
from ledgerline.ledger.concurrency import Strategy
from ledgerline.ledger.consistency import find_violations
from tests.conftest import app_settings
from tests.integration.helpers import account, balance, new_key, transfer

pytestmark = pytest.mark.db


def retries(r: httpx.Response) -> Counter[str]:
    pairs = (kv.split("=") for kv in r.headers["X-Ledger-Retries"].split(","))
    return Counter({k: int(v) for k, v in pairs})


async def consistent(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}


@pytest.fixture
async def world(client: httpx.AsyncClient) -> int:
    return await account(client, "world", type="equity", allow_negative=True)


async def funded(client: httpx.AsyncClient, world: int, ref: str, amount: int) -> int:
    acct = await account(client, ref)
    assert (await transfer(client, world, acct, amount)).status_code == 201
    return acct


async def test_fifty_writers_cannot_overdraw(
    client: httpx.AsyncClient, world: int, pool: asyncpg.Pool
) -> None:
    alice = await funded(client, world, "alice", 100)
    bob = await account(client, "bob")

    results = await asyncio.gather(*(transfer(client, alice, bob, 10) for _ in range(50)))

    assert Counter(r.status_code for r in results) == {201: 10, 409: 40}
    assert await balance(client, alice) == 0
    assert await balance(client, bob) == 100
    await consistent(pool)


async def test_opposite_directions_never_deadlock(
    client: httpx.AsyncClient, world: int, pool: asyncpg.Pool
) -> None:
    a = await funded(client, world, "a", 10_000)
    b = await funded(client, world, "b", 10_000)

    # A broken lock order livelocks here rather than failing, so bound it.
    async with asyncio.timeout(30):
        results = await asyncio.gather(
            *(transfer(client, a, b, 1) if i % 2 else transfer(client, b, a, 1) for i in range(100))
        )

    assert {r.status_code for r in results} == {201}
    assert sum(retries(r)["deadlock"] for r in results) == 0
    assert await balance(client, a) + await balance(client, b) == 20_000
    await consistent(pool)


async def test_unordered_locks_do_deadlock(
    admin: asyncpg.Pool, pool: asyncpg.Pool, clean: None
) -> None:
    """Why the fixed order matters: lock the same two rows in opposite orders, by hand."""
    ids = [
        await admin.fetchval(
            "INSERT INTO ledger.accounts (external_ref, type, currency)"
            " VALUES ($1, 'liability', 'USD') RETURNING id",
            ref,
        )
        for ref in ("a", "b")
    ]
    await admin.execute(
        "INSERT INTO ledger.account_balances (account_id, balance, updated_at)"
        " SELECT unnest($1::bigint[]), 0, now()",
        ids,
    )
    lock = "SELECT 1 FROM ledger.account_balances WHERE account_id = $1 FOR UPDATE"
    first_locks_held = asyncio.Barrier(2)

    async def tx(first: int, second: int) -> None:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(lock, first)
            await first_locks_held.wait()
            await conn.execute(lock, second)

    outcomes = await asyncio.gather(tx(ids[0], ids[1]), tx(ids[1], ids[0]), return_exceptions=True)

    assert sum(isinstance(o, asyncpg.DeadlockDetectedError) for o in outcomes) == 1


@pytest.mark.parametrize("strategy", [Strategy.SERIALIZABLE, Strategy.OPTIMISTIC])
async def test_exhausted_retries_return_503_and_release_the_key(
    pool: asyncpg.Pool, clean: None, strategy: Strategy
) -> None:
    app = create_app(app_settings(strategy, max_attempts=1), pool=pool)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        world = await account(client, "world", type="equity", allow_negative=True)
        hot = await account(client, "hot")
        keys = [new_key() for _ in range(30)]

        results = await asyncio.gather(*(transfer(client, world, hot, 1, key=k) for k in keys))

        statuses = Counter(r.status_code for r in results)
        assert set(statuses) <= {201, 503}
        assert statuses[503] > 0
        lost = [k for k, r in zip(keys, results, strict=True) if r.status_code == 503]
        assert results[keys.index(lost[0])].json()["error"]["code"] == "contention"

        # Nothing was stored for those keys, so a calm retry succeeds.
        for k in lost:
            assert (await transfer(client, world, hot, 1, key=k)).status_code == 201
        assert await balance(client, hot) == 30
    await consistent(pool)


async def test_locking_needs_no_retries_on_a_hot_account(pool: asyncpg.Pool, clean: None) -> None:
    app = create_app(app_settings(Strategy.LOCKING, max_attempts=1), pool=pool)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        world = await account(client, "world", type="equity", allow_negative=True)
        hot = await account(client, "hot")

        results = await asyncio.gather(*(transfer(client, world, hot, 1) for _ in range(30)))

        assert {r.status_code for r in results} == {201}
        assert sum(sum(retries(r).values()) for r in results) == 0
        assert await balance(client, hot) == 30
