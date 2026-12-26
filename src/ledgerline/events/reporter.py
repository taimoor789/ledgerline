"""Builds the daily activity report from entry events.

  uv run python -m ledgerline.events.reporter

Each batch updates the report and records its event ids in one transaction, then commits its place
in the stream. A repeated event finds its id already there and changes nothing.
"""

import asyncio
import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import asyncpg
from aiokafka import AIOKafkaConsumer

from ledgerline import telemetry
from ledgerline.db import create_pool
from ledgerline.events import outbox
from ledgerline.events.config import EventSettings
from ledgerline.events.relay import stop_on_signal

GROUP = "daily-activity"


async def apply(pool: asyncpg.Pool, values: Sequence[bytes]) -> int:
    """Count each event once. Returns how many were new."""
    # A message we can't read raises and stops the reporter: better late than quietly wrong.
    events: dict[int, dict[str, Any]] = {e["id"]: e for e in map(json.loads, values)}
    ids = sorted(events)
    async with pool.acquire() as conn, conn.transaction():
        new = await conn.fetch(
            """
            INSERT INTO reporting.seen_events (event_id, created_at)
            SELECT * FROM unnest($1::bigint[], $2::timestamptz[])
            ON CONFLICT DO NOTHING RETURNING event_id
            """,
            ids,
            [datetime.fromisoformat(events[i]["created_at"]) for i in ids],
        )
        totals: dict[tuple[Any, str, str], list[int]] = defaultdict(lambda: [0, 0])
        for row in new:
            entry = events[row["event_id"]]["payload"]
            day = datetime.fromisoformat(entry["effective_at"]).astimezone(UTC).date()
            debits: dict[str, int] = defaultdict(int)
            for p in entry["postings"]:
                debits[p["currency"]] += p["amount"] if p["direction"] == "debit" else 0
            for currency, amount in debits.items():
                total = totals[day, currency, entry["kind"]]
                total[0] += 1
                total[1] += amount
        # Sorted, so two reporters can't deadlock.
        await conn.executemany(
            """
            INSERT INTO reporting.daily_activity AS d (day, currency, kind, entries, amount)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (day, currency, kind) DO UPDATE
            SET entries = d.entries + excluded.entries, amount = d.amount + excluded.amount
            """,
            [(*key, *totals[key]) for key in sorted(totals)],
        )
    return len(new)


async def main() -> None:
    s = EventSettings()
    telemetry.setup(otlp_endpoint=None, sample_percent=0, sentry_dsn=None)
    stop = stop_on_signal()
    pool = await create_pool(s.events_database_url, 1, 2)
    consumer = AIOKafkaConsumer(
        outbox.ENTRIES,
        bootstrap_servers=s.kafka_servers,
        group_id=GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )
    await consumer.start()
    try:
        while not stop.is_set():
            batch = await consumer.getmany(timeout_ms=200, max_records=500)
            values = [m.value for messages in batch.values() for m in messages]
            if values:
                await apply(pool, values)
                await consumer.commit()
    except Exception:
        telemetry.report("reporter stopped")
        raise
    finally:
        await consumer.stop()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
