"""What tracing costs a transfer: off, every request, and one in ten.

  uv run python -m bench.tracing

Settings take turns within each round, so drift on the machine hits all of them. Reseeds the
`ledgerline` database, like bench.run.
"""

import argparse
import asyncio
import json
import statistics
import sys
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import migrate
from bench.run import ADMIN_URL, OUT, one_run, sh

ENDPOINT = "http://jaeger:4318"
SETTINGS = {"off": ("", "100"), "all": (ENDPOINT, "100"), "one_in_ten": (ENDPOINT, "10")}


def start(setting: str) -> None:
    endpoint, percent = SETTINGS[setting]
    env = {"LEDGERLINE_OTLP_ENDPOINT": endpoint, "LEDGERLINE_TRACE_SAMPLE_PERCENT": percent}
    up = ("docker", "compose", "--profile", "api", "up", "-d", "--wait", "--force-recreate", "api")
    sh(*up, env=env)


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--rounds", type=int, default=4)
    p.add_argument("--duration", type=int, default=6)
    p.add_argument("--warmup", type=int, default=3)
    p.add_argument("--accounts", type=int, default=1000)
    p.add_argument("--vus", type=int, default=8)
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()
    git = meta.git()
    if git["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    migrate("ledgerline")
    sh("docker", "compose", "--profile", "api", "build", "-q", "api")
    sh("docker", "compose", "--profile", "observe", "up", "-d", "jaeger")
    started = meta.now()
    runs: dict[str, list[dict[str, Any]]] = {s: [] for s in SETTINGS}
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        for n in range(args.rounds):
            # Rotate who goes first.
            order = list(SETTINGS)[n % 3 :] + list(SETTINGS)[: n % 3]
            for setting in order:
                start(setting)
                cell = {
                    "strategy": f"tracing-{setting}", "contention": "uniform", "trigger": "on",
                    "vus": args.vus,
                }  # fmt: skip
                run = await one_run(conn, args, cell, n)
                run.pop("top_statements")
                runs[setting].append(run)
    finally:
        await conn.close()
    keys = ("throughput_ok_per_s", "p50_ms", "p95_ms")
    summary = {
        s: {k: round(statistics.median(r[k] for r in rs), 2) for k in keys}
        | {"ok_per_s_range": [f(r["throughput_ok_per_s"] for r in rs) for f in (min, max)]}
        for s, rs in runs.items()
    }
    result = {
        "benchmark": "tracing",
        "started_at": started,
        "finished_at": meta.now(),
        "git": git,
        "machine": meta.machine(),
        "params": {k: v for k, v in vars(args).items() if k != "allow_dirty"},
        "summary": summary,
        "runs": runs,
    }
    path = OUT / f"tracing-{started.replace(':', '').replace('+0000', 'Z')}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print("wrote", path)
    ok = all(
        r["checks"]["entries_match_ok_responses"] and not r["checks"]["invariant_violations"]
        for rs in runs.values()
        for r in rs
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
