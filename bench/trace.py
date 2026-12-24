"""trace_funds latency by depth, and what each index is worth.

Usage:  uv run python -m bench.trace        # needs bench.ingest to have run first
Compares the shipped function with the same trace over raw postings, with and without the
postings(entry_id) index. Index changes happen in a transaction that is always rolled back.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import url

OUT = Path(__file__).resolve().parent.parent / "results" / "bench"
START, UNTIL = datetime(2022, 9, 1, tzinfo=UTC), datetime(2022, 9, 11, tzinfo=UTC)
WINDOW = timedelta(days=3)
FANOUT, FIRST = 25, 200

SHIPPED = "SELECT * FROM agent.trace_funds($1, 'out', $2, $3, 0, $4, $5, $6, $7)"

# The same rules, but pairing payer and payee through postings.entry_id at every hop.
_PAY = """
  SELECT o.entry_id, o.effective_at AS at, i.account_id AS dst, abs(o.amount) AS amount
  FROM ledger.postings o
  JOIN ledger.postings i ON i.entry_id = o.entry_id AND i.effective_at = o.effective_at
   AND i.amount < 0 AND i.account_id <> o.account_id
  JOIN ledger.accounts ia ON ia.id = i.account_id AND ia.type = 'liability'
  WHERE o.amount > 0
"""
RAW = f"""
WITH RECURSIVE t AS (
  (SELECT 1 AS hop, x.* FROM ({_PAY} AND o.account_id = $1 AND o.effective_at >= $4
     AND o.effective_at < $5) x ORDER BY amount DESC, entry_id LIMIT $7)
  UNION
  SELECT t.hop + 1, n.entry_id, n.at, n.dst, n.amount
  FROM t CROSS JOIN LATERAL (
    SELECT x.*, count(*) OVER () AS fan FROM ({_PAY} AND o.account_id = t.dst
      AND o.effective_at > t.at AND o.effective_at <= t.at + $3::interval
      AND o.effective_at < $5 LIMIT $6 + 1) x) n
  WHERE t.hop < $2 AND t.dst <> $1 AND n.fan <= $6
)
SELECT entry_id, min(hop) FROM t GROUP BY 1
"""  # noqa: S608


async def pick(conn: asyncpg.Connection, n: int) -> dict[str, list[int]]:
    """Accounts in three sizes, chosen the same way every time."""
    rows = await conn.fetch(
        "SELECT from_account_id AS id, count(*) AS n FROM agent.payments"
        " WHERE from_account_id <> to_account_id GROUP BY 1 ORDER BY 1"
    )
    groups: dict[str, list[int]] = {
        "typical_2_to_10": [r["id"] for r in rows if 2 <= r["n"] <= 10],
        "busy_50_to_200": [r["id"] for r in rows if 50 <= r["n"] <= 200],
    }
    picked = {k: v[:: max(1, len(v) // n)][:n] for k, v in groups.items()}
    picked["busiest"] = [max(rows, key=lambda r: r["n"])["id"]]
    return picked


async def measure(
    conn: asyncpg.Connection, sql: str, accounts: list[int], depth: int, timeout_ms: int
) -> dict[str, Any]:
    times: list[float] = []
    found: list[int] = []
    stopped = 0
    for account in accounts:
        args = (account, depth, WINDOW, START, UNTIL, FANOUT, FIRST)
        for warm in (True, False):
            began = time.perf_counter()
            try:
                async with conn.transaction():
                    await conn.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                    rows = await conn.fetch(sql, *args)
            except asyncpg.QueryCanceledError:
                stopped += 1
                times.append(timeout_ms)
                break
            if not warm:
                times.append((time.perf_counter() - began) * 1000)
                found.append(len(rows))
        if stopped >= 2:
            break  # Enough to know; don't wait for the rest.
    times.sort()
    return {
        "accounts": len(accounts),
        "measured": len(times),
        "timed_out": stopped,
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(times[min(len(times) - 1, len(times) * 95 // 100)], 2),
        "max_ms": round(times[-1], 2),
        "payments_found_max": max(found, default=None),
        "payments_found": sum(found),
    }


async def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--accounts", type=int, default=60, help="per size group")
    p.add_argument("--timeout-ms", type=int, default=5_000)
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()
    source = meta.git()
    if source["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    now = datetime.now(UTC)
    conn = await asyncpg.connect(url(args.database))
    results: dict[str, Any] = {}
    try:
        groups = await pick(conn, args.accounts)

        async def variant(name: str, sql: str, depths: range) -> None:
            results[name] = {}
            for group, accounts in groups.items():
                for depth in depths:
                    r = await measure(conn, sql, accounts, depth, args.timeout_ms)
                    results[name][f"{group}/depth{depth}"] = r
                    print(name, group, depth, r, flush=True)

        await conn.execute("SET plan_cache_mode = force_custom_plan")
        await variant("shipped_payments_view", SHIPPED, range(1, 6))
        await variant("raw_postings", RAW, range(2, 6))
        change = conn.transaction()
        await change.start()
        try:
            await conn.execute("DROP INDEX ledger.postings_entry_id")
            await variant("raw_postings_no_entry_index", RAW, range(2, 3))
        finally:
            await change.rollback()
        # Same payments either way, or the timings mean nothing.
        for key, r in results["raw_postings"].items():
            other = results["shipped_payments_view"][key]
            if not r["timed_out"] and r["payments_found"] != other["payments_found"]:
                raise RuntimeError(f"variants disagree at {key}")
        pg = await meta.postgres(conn)
    finally:
        await conn.close()
    report = {
        "benchmark": "trace_funds",
        "timestamp": now.isoformat(),
        "git": source,
        "machine": meta.machine(),
        "postgres": pg,
        "params": {
            "database": args.database, "window_days": WINDOW.days, "fanout": FANOUT,
            "first": FIRST, "timeout_ms": args.timeout_ms, "accounts_per_group": args.accounts,
        },
        "notes": ["warm cache: one untimed run per account, then one timed run"],
        "results": results,
    }  # fmt: skip
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"trace-{now:%Y-%m-%dT%H%M%SZ}.json"
    out.write_text(json.dumps(report, indent=2, default=str))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
