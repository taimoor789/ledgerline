"""How long a transfer takes to reach the report, through the outbox, relay, Kafka and reporter.

  uv run python -m bench.outbox

Lag runs from the start of the transfer's transaction to the report counting it, both read from
Postgres's clock. Reseeds the `ledgerline` database, like bench.run.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import migrate
from bench.run import ADMIN_URL, OUT, one_run, sh

LAG = """
    SELECT count(*) AS events,
      percentile_cont(ARRAY[0.5, 0.95, 0.99, 1]) WITHIN GROUP (
        ORDER BY extract(epoch FROM seen_at - created_at) * 1000) AS ms
    FROM reporting.seen_events WHERE event_id > $1
"""
TOTAL = "SELECT coalesce(sum(entries), 0)::bigint, coalesce(sum(amount), 0)::bigint"
REPORTED = TOTAL + " FROM reporting.daily_activity WHERE kind = 'transfer'"
WAITING = "SELECT count(*) FROM ledger.outbox_events o WHERE NOT EXISTS (\
SELECT 1 FROM reporting.seen_events s WHERE s.event_id = o.id)"


async def drain(conn: asyncpg.Connection, seconds: float = 60) -> float:
    """Wait until the report has everything. Returns how long that took."""
    began = time.monotonic()
    while await conn.fetchval(WAITING):
        if time.monotonic() - began > seconds:
            sys.exit(f"events still missing from the report after {seconds} s")
        await asyncio.sleep(0.1)
    return time.monotonic() - began


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--duration", type=int, default=10)
    p.add_argument("--warmup", type=int, default=0)
    p.add_argument("--accounts", type=int, default=1000)
    p.add_argument("--vus", type=lambda s: [int(v) for v in s.split(",")], default=[1, 8])
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()
    git = meta.git()
    if git["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    migrate("ledgerline")
    up = ("docker", "compose", "--profile", "api", "--profile", "events", "up", "-d", "--build")
    sh(*up, "--quiet-build", "--wait", "api", "redpanda")
    sh(*up, "--quiet-build", "relay", "reporter")  # no health checks to wait for
    started = meta.now()
    conn = await asyncpg.connect(ADMIN_URL)
    cells: list[dict[str, Any]] = []
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        await drain(conn)
        for vus in args.vus:
            cell = {"strategy": "outbox", "contention": "uniform", "trigger": "on", "vus": vus}
            runs = []
            for n in range(args.runs):
                last = await conn.fetchval(
                    "SELECT coalesce(max(event_id), 0) FROM reporting.seen_events"
                )
                before = await conn.fetchrow(REPORTED)
                run = await one_run(conn, args, cell, n)
                catch_up = await drain(conn)
                after = await conn.fetchrow(REPORTED)
                lag = await conn.fetchrow(LAG, last)
                assert before
                assert after
                assert lag
                debits = await conn.fetchval(
                    "SELECT sum(p.amount)::bigint FROM ledger.postings p"
                    " JOIN ledger.journal_entries e ON e.id = p.entry_id"
                    " WHERE p.amount > 0 AND e.memo IS DISTINCT FROM 'seed'"
                )
                p50, p95, p99, worst = (round(float(v), 1) for v in lag["ms"])
                made = run["checks"]["entries_created"]
                run.pop("top_statements")
                run |= {"lag_p50_ms": p50, "lag_p95_ms": p95, "lag_p99_ms": p99}
                run |= {"lag_max_ms": worst, "catch_up_s": round(catch_up, 2)}
                run["checks"]["events_match_entries"] = lag["events"] == made
                run["checks"]["report_matches_ledger"] = (
                    after[0] - before[0] == made and after[1] - before[1] == debits
                )
                runs.append(run)
            keys = ("throughput_ok_per_s", "p95_ms", "lag_p50_ms", "lag_p95_ms", "lag_p99_ms")
            median = {k: round(statistics.median(r[k] for r in runs), 1) for k in keys}
            cells.append({"vus": vus, "median": median, "runs": runs})
            print(vus, "clients:", median, flush=True)
        result = {
            "benchmark": "outbox",
            "started_at": started,
            "finished_at": meta.now(),
            "git": git,
            "machine": meta.machine(),
            "postgres": await meta.postgres(conn),
            "params": {k: v for k, v in vars(args).items() if k != "allow_dirty"},
            "cells": cells,
        }
    finally:
        await conn.close()
    path = OUT / f"outbox-{started.replace(':', '').replace('+0000', 'Z')}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print("wrote", path)
    ok = all(
        r["checks"]["events_match_entries"]
        and r["checks"]["report_matches_ledger"]
        and r["checks"]["entries_match_ok_responses"]
        and not r["checks"]["invariant_violations"]
        for c in cells
        for r in c["runs"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
