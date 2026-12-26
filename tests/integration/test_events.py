"""Every committed entry becomes one event, and is counted once however often it's delivered."""

import asyncio
import json
from collections.abc import Sequence
from datetime import timedelta

import asyncpg
import httpx
import pytest

from ledgerline.events import relay, reporter
from ledgerline.events.relay import Message
from tests.integration.helpers import account, new_key, post, transfer

pytestmark = pytest.mark.db


class Broker:
    def __init__(self) -> None:
        self.got: list[Message] = []
        self.down = False

    async def send(self, messages: Sequence[Message]) -> None:
        if self.down:
            raise OSError("broker is down")
        self.got.extend(messages)

    @property
    def ids(self) -> list[int]:
        return [json.loads(m.value)["id"] for m in self.got]


async def _fund(client: httpx.AsyncClient) -> tuple[int, int]:
    world = await account(client, "world", type="equity", allow_negative=True)
    alice = await account(client, "alice")
    bob = await account(client, "bob")
    body = {
        "currency": "USD",
        "legs": [
            {"account_id": world, "direction": "debit", "amount": 1000},
            {"account_id": alice, "direction": "credit", "amount": 1000},
        ],
    }
    assert (await post(client, "/entries", body)).status_code == 201
    return alice, bob


async def _waiting(admin: asyncpg.Pool) -> int:
    n: int = await admin.fetchval(
        "SELECT count(*) FROM ledger.outbox_events WHERE published_at IS NULL"
    )
    return n


async def _report(admin: asyncpg.Pool) -> dict[str, tuple[int, int]]:
    rows = await admin.fetch("SELECT kind, entries, amount FROM reporting.daily_activity")
    return {r["kind"]: (r["entries"], r["amount"]) for r in rows}


async def test_only_committed_entries_make_events(
    client: httpx.AsyncClient, admin: asyncpg.Pool
) -> None:
    alice, bob = await _fund(client)
    key = new_key()
    first = await transfer(client, alice, bob, 300, key=key)
    assert (await transfer(client, alice, bob, 300, key=key)).json() == first.json()
    assert (await transfer(client, alice, bob, 5000)).status_code == 409
    undo = await post(client, f"/entries/{first.json()['entry_id']}/reversals", {})
    assert undo.status_code == 201
    rows = await admin.fetch("SELECT key, payload FROM ledger.outbox_events ORDER BY id")
    entries = await admin.fetch("SELECT id FROM ledger.journal_entries ORDER BY id")
    assert [int(r["key"]) for r in rows] == [r["id"] for r in entries]
    assert [r["payload"]["kind"] for r in rows][1:] == ["transfer", "reverse"]
    assert rows[1]["payload"]["entry_id"] == first.json()["entry_id"]


async def test_events_reach_the_report_once(
    client: httpx.AsyncClient, admin: asyncpg.Pool, events_pool: asyncpg.Pool
) -> None:
    alice, bob = await _fund(client)
    for amount in (100, 250):
        await transfer(client, alice, bob, amount)
    broker = Broker()
    while await relay.send_batch(events_pool, broker.send, limit=2):
        pass
    assert await _waiting(admin) == 0
    assert broker.ids == sorted(set(broker.ids))
    assert len(broker.ids) == 3
    values = [m.value for m in broker.got]
    assert await reporter.apply(events_pool, values) == 3
    once = await _report(admin)
    assert once["transfer"] == (2, 350)
    # Delivered again, alone and doubled up in one batch.
    assert await reporter.apply(events_pool, values + values) == 0
    assert await _report(admin) == once


async def test_a_failed_send_leaves_events_waiting(
    client: httpx.AsyncClient, admin: asyncpg.Pool, events_pool: asyncpg.Pool
) -> None:
    await _fund(client)
    broker = Broker()
    broker.down = True
    with pytest.raises(OSError, match="down"):
        await relay.send_batch(events_pool, broker.send)
    assert await _waiting(admin) == 1
    broker.down = False
    assert await relay.send_batch(events_pool, broker.send) == 1


async def test_a_crash_after_sending_repeats_the_event(
    client: httpx.AsyncClient, admin: asyncpg.Pool, events_pool: asyncpg.Pool
) -> None:
    await _fund(client)
    broker = Broker()

    async def send_then_crash(messages: Sequence[Message]) -> None:
        await broker.send(messages)
        raise OSError("crashed before marking")

    with pytest.raises(OSError, match="crashed"):
        await relay.send_batch(events_pool, send_then_crash)
    await relay.send_batch(events_pool, broker.send)
    assert len(broker.ids) == 2
    assert len(set(broker.ids)) == 1
    assert await reporter.apply(events_pool, [m.value for m in broker.got]) == 1


async def test_a_slow_transaction_is_not_skipped(
    client: httpx.AsyncClient, pool: asyncpg.Pool, events_pool: asyncpg.Pool, admin: asyncpg.Pool
) -> None:
    add = "INSERT INTO ledger.outbox_events (topic, key, payload) VALUES ('t', $1, '{}')"
    broker = Broker()
    async with pool.acquire() as slow:
        tx = slow.transaction()
        await tx.start()
        await slow.execute(add, "slow")
        await pool.execute(add, "fast")
        assert await relay.send_batch(events_pool, broker.send) == 1
        await tx.commit()
    assert await relay.send_batch(events_pool, broker.send) == 1
    assert [m.key for m in broker.got] == [b"fast", b"slow"]
    assert broker.ids[1] < broker.ids[0]


async def test_two_relays_do_not_send_the_same_event(
    client: httpx.AsyncClient, admin: asyncpg.Pool, events_pool: asyncpg.Pool
) -> None:
    await admin.execute(
        "INSERT INTO ledger.outbox_events (topic, key, payload)"
        " SELECT 't', g::text, '{}' FROM generate_series(1, 10) g"
    )
    broker = Broker()
    both = asyncio.Barrier(2)

    async def send(messages: Sequence[Message]) -> None:
        await both.wait()
        await broker.send(messages)

    async with asyncio.timeout(10):
        await asyncio.gather(*(relay.send_batch(events_pool, send, limit=5) for _ in range(2)))
    assert sorted(broker.ids) == sorted(set(broker.ids))
    assert len(broker.ids) == 10


async def test_the_relay_keeps_going_after_a_failure(
    client: httpx.AsyncClient,
    admin: asyncpg.Pool,
    events_pool: asyncpg.Pool,
) -> None:
    await _fund(client)
    broker, stop = Broker(), asyncio.Event()
    failures: list[int] = []

    async def flaky(messages: Sequence[Message]) -> None:
        if not failures:
            failures.append(1)
            raise OSError("blip")
        await broker.send(messages)
        stop.set()

    async with asyncio.timeout(20):
        await relay.run(events_pool, flaky, stop)
    assert len(broker.ids) == 1


async def test_only_old_sent_events_are_deleted(
    client: httpx.AsyncClient, admin: asyncpg.Pool, events_pool: asyncpg.Pool
) -> None:
    await admin.execute(
        "INSERT INTO ledger.outbox_events (topic, key, payload, created_at, published_at) VALUES"
        " ('t', 'old', '{}', now() - interval '9 days', now() - interval '8 days'),"
        " ('t', 'recent', '{}', now(), now()),"
        " ('t', 'waiting', '{}', now() - interval '9 days', NULL)"
    )
    await relay.prune(events_pool, timedelta(days=7))
    rows = await admin.fetch("SELECT key FROM ledger.outbox_events ORDER BY id")
    assert [r["key"] for r in rows] == ["recent", "waiting"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM ledger.postings",
        "SELECT * FROM ledger.accounts",
        "INSERT INTO ledger.outbox_events (topic, key, payload) VALUES ('t', 'k', '{}')",
        "UPDATE ledger.outbox_events SET payload = '{}'",
        "DELETE FROM reporting.seen_events",
    ],
)
async def test_the_event_worker_can_do_nothing_else(events_pool: asyncpg.Pool, sql: str) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await events_pool.execute(sql)
