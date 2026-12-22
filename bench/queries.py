"""Read-query experiments on a loaded database: indexes, BRIN vs B-tree, pruning, balances.

Usage:  uv run python -m bench.queries               # needs bench.ingest to have run first
Each query runs warm, several times per variant; one EXPLAIN (ANALYZE, BUFFERS) per variant
goes to results/plans/<stem>/. Summary: results/bench/queries-<timestamp>.json and .md.
The shipped indexes are restored at the end, whatever happens.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import url
from ledgerline.ledger.queries import EARLIEST, LATEST, MAX_ID

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "bench"
PLANS = ROOT / "results" / "plans"

SHIPPED = (
    "CREATE INDEX postings_account_statement ON ledger.postings"
    " (account_id, effective_at DESC, id DESC) INCLUDE (amount, entry_id)"
)
STATEMENT_INDEXES = {
    "none": None,
    "account_time": "CREATE INDEX postings_account_statement ON ledger.postings"
    " (account_id, effective_at DESC)",
    "covering": SHIPPED,
}
TIME_INDEXES = {
    "partitions_only": None,
    "btree": "CREATE INDEX postings_time ON ledger.postings (effective_at)",
    "brin": "CREATE INDEX postings_time ON ledger.postings USING brin (effective_at)",
}
SHIPPED_TIME = TIME_INDEXES["brin"]

STATEMENT = """
    SELECT id, entry_id, effective_at, amount FROM ledger.postings
    WHERE account_id = $1 AND effective_at >= $2 AND effective_at < $3
      AND (effective_at, id) < ($4, $5)
    ORDER BY effective_at DESC, id DESC LIMIT 51
"""
STATEMENT_OFFSET = """
    SELECT id, entry_id, effective_at, amount FROM ledger.postings
    WHERE account_id = $1
    ORDER BY effective_at DESC, id DESC OFFSET $2 LIMIT 51
"""
WINDOW_TOTALS = """
    SELECT currency, count(*), sum(abs(amount)) FROM ledger.postings
    WHERE effective_at >= $1 AND effective_at < $2 GROUP BY currency
"""
BALANCE_SUM = "SELECT sum(amount) FROM ledger.postings WHERE account_id = $1"
BALANCE_SUM_ASOF = (
    "SELECT sum(amount) FROM ledger.postings WHERE account_id = $1 AND effective_at < $2"
)
BALANCE_TABLE = "SELECT balance FROM ledger.account_balances WHERE account_id = $1"
BALANCE_SNAPSHOT_ASOF = """
    SELECT coalesce((SELECT balance FROM bench.daily_balances
                     WHERE account_id = $1 AND day < $3 ORDER BY day DESC LIMIT 1), 0)
         + coalesce((SELECT sum(amount) FROM ledger.postings
                     WHERE account_id = $1 AND effective_at < $2
                       AND effective_at >= $3::timestamp AT TIME ZONE 'UTC'), 0)
"""
BUILD_SNAPSHOTS = """
    CREATE TABLE bench.daily_balances AS
    SELECT account_id, day,
           sum(delta) OVER (PARTITION BY account_id ORDER BY day)::bigint AS balance
    FROM (SELECT account_id, (effective_at AT TIME ZONE 'UTC')::date AS day, sum(amount) AS delta
          FROM ledger.postings GROUP BY 1, 2) d;
    ALTER TABLE bench.daily_balances ADD PRIMARY KEY (account_id, day);
    ANALYZE bench.daily_balances;
"""


@dataclass(frozen=True)
class Query:
    name: str
    sql: str
    args: tuple[Any, ...]


def summarize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """The facts worth comparing across variants, pulled from EXPLAIN JSON."""
    nodes: list[dict[str, Any]] = []

    def walk(n: dict[str, Any]) -> None:
        nodes.append(n)
        for child in n.get("Plans", []):
            walk(child)

    root = plan["Plan"]
    walk(root)
    scans = [n for n in nodes if "Scan" in n["Node Type"]]
    return {
        "execution_ms": plan["Execution Time"],
        "planning_ms": plan["Planning Time"],
        "scan_types": sorted({n["Node Type"] for n in scans}),
        "relations_scanned": len({n.get("Relation Name") for n in scans if "Relation Name" in n}),
        "subplans_removed": sum(n.get("Subplans Removed", 0) for n in nodes),
        "shared_hit_blocks": root.get("Shared Hit Blocks", 0),
        "shared_read_blocks": root.get("Shared Read Blocks", 0),
        "heap_fetches": sum(n.get("Heap Fetches", 0) for n in nodes),
        "rows": root.get("Actual Rows"),
    }


async def measure(conn: asyncpg.Connection, q: Query, runs: int, warmup: int) -> dict[str, Any]:
    for _ in range(warmup):
        await conn.fetch(q.sql, *q.args)
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        await conn.fetch(q.sql, *q.args)
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    raw = await conn.fetchval(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {q.sql}", *q.args)
    plan = json.loads(raw)[0]
    return {
        "p50_ms": round(statistics.median(times), 3),
        "p95_ms": round(times[min(len(times) - 1, int(len(times) * 0.95))], 3),
        "min_ms": round(times[0], 3),
        "runs": runs,
        "plan": summarize_plan(plan),
        "_explain": plan,
    }


async def index_bytes(conn: asyncpg.Connection, name: str) -> int:
    # A partitioned index is empty itself; its per-partition children hold the data.
    return int(
        await conn.fetchval(
            "SELECT coalesce(sum(pg_relation_size(inhrelid)), 0)::bigint FROM pg_inherits"
            " WHERE inhparent = $1::regclass",
            f"ledger.{name}",
        )
    )


async def set_index(conn: asyncpg.Connection, name: str, ddl: str | None) -> dict[str, Any]:
    await conn.execute(f"DROP INDEX IF EXISTS ledger.{name}")
    built_s = 0.0
    if ddl:
        t = time.perf_counter()
        await conn.execute(ddl)
        built_s = time.perf_counter() - t
    await conn.execute("VACUUM (ANALYZE) ledger.postings")
    return {
        "build_s": round(built_s, 1),
        "bytes": await index_bytes(conn, name) if ddl else 0,
    }


async def experiment(
    conn: asyncpg.Connection,
    name: str,
    variants: dict[str, Callable[[], Awaitable[dict[str, Any]]]],
    queries: list[Query],
    args: argparse.Namespace,
    plans: Path,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for variant, setup in variants.items():
        info = await setup()
        print(f"{name}/{variant}: {info}", flush=True)
        results = {}
        for q in queries:
            r = await measure(conn, q, args.runs, args.warmup)
            path = plans / name / variant / f"{q.name}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(r.pop("_explain"), indent=2) + "\n")
            results[q.name] = r
            print(f"  {q.name}: p50 {r['p50_ms']} ms, {r['plan']['scan_types']}", flush=True)
        out[variant] = {"setup": info, "queries": results}
    return out


async def pick_accounts(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = await conn.fetch(
        """
        SELECT p.account_id, count(*) AS n FROM ledger.postings p
        JOIN ledger.accounts a ON a.id = p.account_id AND a.type = 'liability'
        GROUP BY 1 ORDER BY n DESC, account_id
        """
    )
    hot = rows[0]
    median = rows[len(rows) // 2]
    return {
        "hot": {"id": hot["account_id"], "postings": hot["n"]},
        "median": {"id": median["account_id"], "postings": median["n"]},
    }


async def nth_cursor(conn: asyncpg.Connection, account_id: int, n: int) -> tuple[datetime, int]:
    row = await conn.fetchrow(
        "SELECT effective_at, id FROM ledger.postings WHERE account_id = $1"
        " ORDER BY effective_at DESC, id DESC OFFSET $2 LIMIT 1",
        account_id,
        n - 1,
    )
    assert row is not None, "account has too few postings for the deep-page query"
    return row["effective_at"], row["id"]


async def main(args: argparse.Namespace) -> int:
    git = meta.git()
    if git["dirty"] and not args.allow_dirty:
        print("working tree is dirty; commit first or pass --allow-dirty", file=sys.stderr)
        return 2
    started = meta.now()
    stem = f"queries-{started.replace(':', '').replace('+0000', 'Z')}"
    plans = PLANS / stem
    conn = await asyncpg.connect(url(args.database))
    try:
        accounts = await pick_accounts(conn)
        hot, med = accounts["hot"]["id"], accounts["median"]["id"]
        day = datetime.fromisoformat(args.day)
        deep_at, deep_id = await nth_cursor(conn, hot, args.deep)
        statement_q = [
            Query("statement_hot", STATEMENT, (hot, EARLIEST, LATEST, LATEST, MAX_ID)),
            Query("statement_median", STATEMENT, (med, EARLIEST, LATEST, LATEST, MAX_ID)),
            Query("statement_hot_deep_keyset", STATEMENT,
                  (hot, EARLIEST, LATEST, deep_at, deep_id)),
            Query("statement_hot_deep_offset", STATEMENT_OFFSET, (hot, args.deep)),
            Query("statement_hot_one_day", STATEMENT,
                  (hot, day, day + timedelta(days=1), LATEST, MAX_ID)),
            Query("balance_sum_hot", BALANCE_SUM, (hot,)),
        ]  # fmt: skip
        window_q = [
            Query("totals_one_hour", WINDOW_TOTALS, (day, day + timedelta(hours=1))),
            Query("totals_one_day", WINDOW_TOTALS, (day, day + timedelta(days=1))),
        ]

        async def stmt_variant(ddl: str | None) -> dict[str, Any]:
            return await set_index(conn, "postings_account_statement", ddl)

        async def time_variant(ddl: str | None) -> dict[str, Any]:
            return await set_index(conn, "postings_time", ddl)

        async def pruning(on: bool) -> dict[str, Any]:
            await conn.execute(f"SET enable_partition_pruning = {'on' if on else 'off'}")
            return {"enable_partition_pruning": on}

        async def plan_cache(mode: str) -> dict[str, Any]:
            await conn.execute(f"SET plan_cache_mode = {mode}")
            return {"plan_cache_mode": mode}

        result_experiments: dict[str, Any] = {}
        result_experiments["plan_cache"] = await experiment(
            conn,
            "plan_cache",
            {m: partial(plan_cache, m) for m in ("force_generic_plan", "force_custom_plan")},
            [statement_q[0], statement_q[2], statement_q[1], statement_q[5]],
            args,
            plans,
        )
        # The API plans read queries with their real values; measure the same way.
        await plan_cache("force_custom_plan")
        result_experiments["statement_index"] = await experiment(
            conn,
            "statement_index",
            {k: partial(stmt_variant, d) for k, d in STATEMENT_INDEXES.items()},
            statement_q,
            args,
            plans,
        )
        await stmt_variant(SHIPPED)
        result_experiments["time_index"] = await experiment(
            conn,
            "time_index",
            {k: partial(time_variant, d) for k, d in TIME_INDEXES.items()},
            window_q,
            args,
            plans,
        )
        await time_variant(SHIPPED_TIME)
        result_experiments["partition_pruning"] = await experiment(
            conn,
            "partition_pruning",
            {"on": partial(pruning, True), "off": partial(pruning, False)},
            [statement_q[4], *window_q],
            args,
            plans,
        )
        await pruning(True)

        await conn.execute("CREATE SCHEMA IF NOT EXISTS bench")
        await conn.execute("DROP TABLE IF EXISTS bench.daily_balances")
        t = time.perf_counter()
        await conn.execute(BUILD_SNAPSHOTS)
        snapshot_build_s = round(time.perf_counter() - t, 1)
        snapshot_bytes = await conn.fetchval(
            "SELECT pg_total_relation_size('bench.daily_balances')"
        )
        asof = day + timedelta(hours=12)

        async def balances_setup() -> dict[str, Any]:
            return {"snapshot_build_s": snapshot_build_s, "snapshot_bytes": snapshot_bytes}

        balance_q = [
            Query(f"{strategy}_{who}", sql, (acct, *extra))
            for who, acct in (("hot", hot), ("median", med))
            for strategy, sql, extra in (
                ("current_from_postings", BALANCE_SUM, ()),
                ("current_from_table", BALANCE_TABLE, ()),
                ("asof_from_postings", BALANCE_SUM_ASOF, (asof,)),
                ("asof_snapshot_plus_delta", BALANCE_SNAPSHOT_ASOF, (asof, asof.date())),
            )
        ]
        result_experiments["balance_strategies"] = await experiment(
            conn, "balance_strategies", {"shipped_indexes": balances_setup}, balance_q, args, plans
        )
        # Same answer from every strategy, or the timings mean nothing.
        for who, acct in (("hot", hot), ("median", med)):
            a = await conn.fetchval(BALANCE_SUM_ASOF, acct, asof)
            b = await conn.fetchval(BALANCE_SNAPSHOT_ASOF, acct, asof, asof.date())
            c = await conn.fetchval(BALANCE_SUM, acct)
            d = await conn.fetchval(BALANCE_TABLE, acct)
            if int(a) != int(b) or int(c) != int(d):
                raise RuntimeError(f"balance strategies disagree for {who}")
        pg = await meta.postgres(conn)
    finally:
        await conn.execute("RESET enable_partition_pruning")
        await set_index(conn, "postings_time", SHIPPED_TIME)
        await set_index(conn, "postings_account_statement", SHIPPED)
        await conn.execute("DROP SCHEMA IF EXISTS bench CASCADE")
        await conn.close()

    result = {
        "benchmark": "queries",
        "schema_version": 1,
        "started_at": started,
        "finished_at": meta.now(),
        "git": git,
        "machine": meta.machine(),
        "postgres": pg,
        "params": {
            "database": args.database,
            "runs": args.runs,
            "warmup": args.warmup,
            "deep_page_offset": args.deep,
            "day": args.day,
            "accounts": accounts,
            "plans_dir": str(plans.relative_to(ROOT)),
        },
        "notes": [
            "warm cache: each query runs `warmup` times before timing",
            "times are client-side wall clock over a local socket into Docker",
            "statement pages fetch 51 rows (50 plus one to know if there is a next page)",
        ],
        "experiments": result_experiments,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{stem}.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
    (OUT / f"{stem}.md").write_text(markdown(result))
    print(markdown(result))
    print(f"wrote {OUT / stem}.json")
    return 0


def markdown(result: dict[str, Any]) -> str:
    lines = [f"# queries\n\ngit {result['git']['sha'][:10]}, {result['started_at']}\n"]
    for exp, variants in result["experiments"].items():
        lines += [f"\n## {exp}\n", "| query | " + " | ".join(variants) + " |"]
        lines.append("|---" * (len(variants) + 1) + "|")
        names = next(iter(variants.values()))["queries"]
        for q in names:
            cells = []
            for v in variants.values():
                r = v["queries"][q]
                cells.append(f"{r['p50_ms']} ms ({', '.join(r['plan']['scan_types'])})")
            lines.append(f"| {q} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--runs", type=int, default=20)
    p.add_argument("--warmup", type=int, default=3)
    p.add_argument("--deep", type=int, default=100_000, help="postings to skip for deep pages")
    p.add_argument("--day", default="2022-09-05T00:00:00+00:00", help="UTC day for range queries")
    p.add_argument("--allow-dirty", action="store_true")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
