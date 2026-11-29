"""Transfer benchmark: strategy x contention x VUs, each cell run several times.

Usage:  uv run python -m bench.run              # full grid, official settings
        uv run python -m bench.run --smoke      # one short cell, used in CI
Results go to results/bench/<name>-<timestamp>.json and .md.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import asyncpg
from alembic import command
from alembic.config import Config

from bench import meta
from bench.report import markdown_table, median_of_runs, parse_k6
from bench.seed import reset_and_seed
from ledgerline.ledger.consistency import find_violations

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "bench"
K6_OUT = OUT / "k6"
ADMIN_URL = os.environ.get(
    "LEDGERLINE_MIGRATION_URL", "postgresql://postgres:postgres@localhost:55432/ledgerline"
)
BALANCE = 10**9  # per account; large enough that 409s don't happen
TRIGGERS = (("postings", "postings_balanced"), ("journal_entries", "entries_balanced"))
TOP_STATEMENTS = """
    SELECT left(query, 160) AS query, calls, round(total_exec_time::numeric, 1) AS total_ms,
           round(mean_exec_time::numeric, 3) AS mean_ms
    FROM pg_stat_statements
    WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
    ORDER BY total_exec_time DESC LIMIT 10
"""


def sh(*cmd: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(cmd, check=True, env={**os.environ, **(env or {})})  # noqa: S603


def start_api(strategy: str) -> None:
    sh(
        "docker",
        "compose",
        "--profile",
        "api",
        "up",
        "-d",
        "--wait",
        "--force-recreate",
        "api",
        env={"LEDGERLINE_TRANSFER_STRATEGY": strategy},
    )


def k6(run_id: str, vus: int, duration_s: int, contention: str, accounts: int) -> dict[str, Any]:
    K6_OUT.mkdir(parents=True, exist_ok=True)
    K6_OUT.chmod(0o777)  # the k6 container runs as another user
    name = f"{run_id}.json"
    env = {
        "VUS": str(vus),
        "DURATION": f"{duration_s}s",
        "CONTENTION": contention,
        "ACCOUNTS": str(accounts),
        "RUN_ID": run_id,
        "SUMMARY_PATH": f"/out/{name}",
    }
    flags = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    sh(
        "docker",
        "compose",
        "--profile",
        "bench",
        "run",
        "--rm",
        "-q",
        *flags,
        "k6",
        "run",
        "--quiet",
        "/scripts/transfers.js",
    )
    summary: dict[str, Any] = json.loads((K6_OUT / name).read_text())
    return summary


async def set_triggers(conn: asyncpg.Connection, enabled: bool) -> None:
    verb = "ENABLE" if enabled else "DISABLE"
    for table, trigger in TRIGGERS:
        await conn.execute(f"ALTER TABLE ledger.{table} {verb} TRIGGER {trigger}")


async def deadlocks(conn: asyncpg.Connection) -> int:
    return int(
        await conn.fetchval(
            "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"
        )
    )


async def entry_count(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval("SELECT count(*) FROM ledger.journal_entries"))


async def one_run(
    conn: asyncpg.Connection, args: argparse.Namespace, cell: dict[str, Any], run: int
) -> dict[str, Any]:
    await reset_and_seed(conn, args.accounts, BALANCE)
    run_id = f"{cell['strategy']}-{cell['contention']}-{cell['trigger']}-{cell['vus']}-{run}"
    if args.warmup:
        k6(f"{run_id}-warmup", cell["vus"], args.warmup, cell["contention"], args.accounts)
    await conn.execute("SELECT pg_stat_statements_reset()")
    before = await entry_count(conn)

    metrics = parse_k6(k6(run_id, cell["vus"], args.duration, cell["contention"], args.accounts))

    created = await entry_count(conn) - before
    violations = await find_violations(conn)
    metrics["checks"] = {
        "entries_created": created,
        "entries_match_ok_responses": created == metrics["ok"],
        "invariant_violations": sum(len(v) for v in violations.values()),
    }
    metrics["top_statements"] = [dict(r) for r in await conn.fetch(TOP_STATEMENTS)]
    for row in metrics["top_statements"]:
        row["total_ms"], row["mean_ms"] = float(row["total_ms"]), float(row["mean_ms"])
    print(
        f"  {run_id}: {metrics['throughput_ok_per_s']} ok/s, p95 {metrics['p95_ms']} ms,"
        f" retries {metrics['retries']}, checks {metrics['checks']}",
        flush=True,
    )
    return metrics


async def main(args: argparse.Namespace) -> int:
    git = meta.git()
    if git["dirty"] and not args.allow_dirty:
        print("working tree is dirty; commit first or pass --allow-dirty", file=sys.stderr)
        return 2

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", ADMIN_URL)
    command.upgrade(cfg, "head")
    sh("docker", "compose", "--profile", "api", "build", "-q", "api")

    conn = await asyncpg.connect(ADMIN_URL)
    await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
    started = meta.now()
    cells: list[dict[str, Any]] = []
    pg_deadlocks: dict[str, int] = {}
    try:
        for strategy in args.strategies:
            start_api(strategy)
            base = await deadlocks(conn)
            for trigger in args.triggers:
                await set_triggers(conn, trigger == "on")
                for contention in args.contention:
                    for vus in args.vus:
                        cell: dict[str, Any] = {
                            "strategy": strategy,
                            "contention": contention,
                            "trigger": trigger,
                            "vus": vus,
                        }
                        cell["runs"] = [
                            await one_run(conn, args, cell, r) for r in range(args.runs)
                        ]
                        cell["median"] = median_of_runs(
                            [
                                {k: v for k, v in r.items() if k != "top_statements"}
                                for r in cell["runs"]
                            ]
                        )
                        cells.append(cell)
            await set_triggers(conn, True)
            # Backends flush their stats when idle; give them time before reading.
            await asyncio.sleep(11)
            pg_deadlocks[strategy] = await deadlocks(conn) - base
        result = {
            "benchmark": args.name,
            "schema_version": 1,
            "started_at": started,
            "finished_at": meta.now(),
            "git": git,
            "machine": meta.machine(),
            "postgres": await meta.postgres(conn),
            "services": meta.compose_limits(),
            "api": {
                "workers": int(os.environ.get("WEB_CONCURRENCY", 3)),
                "pool_max_per_worker": int(os.environ.get("LEDGERLINE_POOL_MAX_SIZE", 20)),
            },
            "params": {k: v for k, v in vars(args).items() if k != "allow_dirty"},
            "notes": [
                "closed-loop load: each VU waits for its response before sending again",
                "ok/s counts 201 responses only; latency percentiles are for 201s",
                "medians across runs; percentiles are the median of per-run percentiles",
                "postgres, api and k6 share one Docker VM with the cpu limits above",
            ],
            "pg_deadlocks_by_strategy": pg_deadlocks,
            "cells": cells,
        }
    finally:
        await set_triggers(conn, True)
        await conn.close()

    OUT.mkdir(parents=True, exist_ok=True)
    stem = f"{args.name}-{started.replace(':', '').replace('+0000', 'Z')}"
    (OUT / f"{stem}.json").write_text(json.dumps(result, indent=2) + "\n")
    (OUT / f"{stem}.md").write_text(
        f"# {args.name}\n\ngit {git['sha'][:10]} ({'dirty' if git['dirty'] else 'clean'}), "
        f"{started}\n\n" + markdown_table(cells)
    )
    print(f"wrote {OUT / stem}.json")
    print(markdown_table(cells))

    bad = [
        c
        for c in cells
        for r in c["runs"]
        if r["checks"]["invariant_violations"] or not r["checks"]["entries_match_ok_responses"]
    ]
    # 503s under contention are a result to report, not a harness failure, except in smoke.
    worst_error_rate = max(c["median"]["error_rate"] for c in cells)
    if bad or (args.smoke and worst_error_rate > args.max_error_rate):
        print(f"FAILED: {len(bad)} runs failed checks, worst error rate {worst_error_rate}")
        return 1
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    csv = lambda s: s.split(",")  # noqa: E731
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--name", default="transfers")
    p.add_argument("--strategies", type=csv, default=["locking", "serializable", "optimistic"])
    p.add_argument("--contention", type=csv, default=["uniform", "hot"])
    p.add_argument("--vus", type=lambda s: [int(v) for v in s.split(",")], default=[1, 4, 16, 64])
    p.add_argument("--triggers", type=csv, default=["on"])
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--duration", type=int, default=30, help="seconds per measured run")
    p.add_argument("--warmup", type=int, default=10, help="seconds of discarded load per run")
    p.add_argument("--accounts", type=int, default=1000)
    p.add_argument("--max-error-rate", type=float, default=0.01, help="smoke only")
    p.add_argument("--allow-dirty", action="store_true")
    p.add_argument("--smoke", action="store_true", help="one short cell, for CI")
    args = p.parse_args(argv)
    if args.smoke:
        args.name, args.strategies, args.contention = "smoke", ["locking"], ["uniform"]
        args.vus, args.runs, args.duration, args.warmup = [8], 1, 30, 0
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
