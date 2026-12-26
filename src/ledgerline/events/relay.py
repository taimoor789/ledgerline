"""Sends outbox events to Kafka, at least once.

  uv run python -m ledgerline.events.relay

An event is marked sent only after the broker confirms it. A crash in between sends it again, so
consumers must skip repeats. Several relays can run at once; order across them isn't promised.
"""

import asyncio
import contextlib
import json
import signal
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

import asyncpg
from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError

from ledgerline import telemetry
from ledgerline.db import create_pool
from ledgerline.events.config import EventSettings

BATCH = 500
IDLE_SECONDS = 0.1
KEEP = timedelta(days=7)
PRUNE_EVERY_SECONDS = 3600


@dataclass(frozen=True)
class Message:
    topic: str
    key: bytes
    value: bytes


Send = Callable[[Sequence[Message]], Awaitable[None]]


async def send_batch(pool: asyncpg.Pool, send: Send, limit: int = BATCH) -> int:
    """Send the oldest waiting events. Returns how many."""
    async with pool.acquire() as conn, conn.transaction():
        # Not "id > last sent": ids are handed out before commit, so a slow transaction's event
        # can appear behind one already sent, and would be missed forever.
        rows = await conn.fetch(
            """
            SELECT id, topic, key, payload, created_at FROM ledger.outbox_events
            WHERE published_at IS NULL ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED
            """,
            limit,
        )
        if not rows:
            return 0
        await send(
            [
                Message(
                    r["topic"],
                    r["key"].encode(),
                    json.dumps(
                        {
                            "id": r["id"],
                            "created_at": r["created_at"].isoformat(),
                            "payload": r["payload"],
                        }
                    ).encode(),
                )
                for r in rows
            ]
        )
        await conn.execute(
            "UPDATE ledger.outbox_events SET published_at = clock_timestamp()"
            " WHERE id = ANY($1::bigint[])",
            [r["id"] for r in rows],
        )
        return len(rows)


async def prune(pool: asyncpg.Pool, keep: timedelta = KEEP) -> None:
    await pool.execute(
        "DELETE FROM ledger.outbox_events WHERE published_at < now() - $1::interval", keep
    )


def kafka_send(producer: AIOKafkaProducer) -> Send:
    async def send(messages: Sequence[Message]) -> None:
        waiting = [await producer.send(m.topic, m.value, key=m.key) for m in messages]
        await asyncio.gather(*waiting)

    return send


async def run(pool: asyncpg.Pool, send: Send, stop: asyncio.Event) -> None:
    """Polls. NOTIFY would wake us sooner, but it makes every commit queue for one lock."""
    pruned = -float(PRUNE_EVERY_SECONDS)
    while not stop.is_set():
        try:
            if time.monotonic() - pruned >= PRUNE_EVERY_SECONDS:
                await prune(pool)
                pruned = time.monotonic()
            wait = 0.0 if await send_batch(pool, send) == BATCH else IDLE_SECONDS
        except (KafkaError, asyncpg.PostgresError, asyncpg.InterfaceError, OSError):
            telemetry.report("relay failed, will retry")
            wait = 2.0
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), wait)


def stop_on_signal() -> asyncio.Event:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    return stop


async def main() -> None:
    s = EventSettings()
    telemetry.setup(otlp_endpoint=None, sample_percent=0, sentry_dsn=None)
    stop = stop_on_signal()
    pool = await create_pool(s.events_database_url, 1, 2)
    producer = AIOKafkaProducer(
        bootstrap_servers=s.kafka_servers, acks="all", enable_idempotence=True
    )
    await producer.start()
    try:
        await run(pool, kafka_send(producer), stop)
    finally:
        await producer.stop()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
