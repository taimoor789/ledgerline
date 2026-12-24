"""Score the question-to-SQL agent against the gold set.

  python -m evals.run --mode check     # no LLM: gold queries through the guard and scorer
  python -m evals.run --mode replay --model M --recording FILE
  python -m evals.run --mode live --first 5      # costs money, up to --budget-cents

`check` proves the harness, guard and gold set agree. It says nothing about any LLM.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from evals.gold import Case, load
from evals.score import same_result
from ledgerline.agent.ask import ask, describe_schema
from ledgerline.agent.budget import BudgetedLLM, RunBudget
from ledgerline.agent.claude import EFFORT, ClaudeLLM
from ledgerline.agent.guard import SCHEMA
from ledgerline.agent.llm import LLM, Completion, RecordingLLM, ReplayLLM, Request
from ledgerline.agent.runner import Limits
from ledgerline.config import Settings
from ledgerline.db import create_pool

AGENT_URL = "postgresql://ledger_agent:ledger_agent@localhost:55432"
CONCURRENCY = 2


class GoldLLM:
    """Stands in for an LLM by giving the right answer. Only for checking the harness."""

    model = "gold"

    def __init__(self, cases: list[Case]) -> None:
        self._reply = {
            c.question: json.dumps({"sql": c.sql} if c.sql else {"refuse": "not in the data"})
            for c in cases
        }

    async def complete(self, request: Request) -> Completion:
        return Completion(self._reply[request.user.split("\n\n")[0]], 0, 0)


async def gold_rows(pool: asyncpg.Pool, sql: str) -> list[tuple[Any, ...]]:
    """The gold SQL exactly as written, not rewritten by the guard."""
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL search_path = {SCHEMA}; SET LOCAL timezone = 'UTC'")
        await conn.execute("SET LOCAL statement_timeout = '60s'; SET LOCAL work_mem = '64MB'")
        return [tuple(r.values()) for r in await conn.fetch(sql)]


async def score_case(
    case: Case, llm: LLM, pool: asyncpg.Pool, limits: Limits, schema: str
) -> dict[str, Any]:
    start = time.perf_counter()
    got = await ask(case.question, llm=llm, pool=pool, limits=limits, schema=schema, explain=False)
    agent_ms = round((time.perf_counter() - start) * 1000)
    row: dict[str, Any] = {
        "id": case.id,
        "difficulty": case.difficulty,
        "tags": case.tags,
        "outcome": got.outcome,
        "sql": got.sql,
        "error": got.error,
        "attempts": got.attempts,
        "input_tokens": got.input_tokens,
        "output_tokens": got.output_tokens,
        "cost_micro_usd": got.cost_micro_usd,
        "llm_failed": got.llm_failed,
        "agent_ms": agent_ms,
    }
    if case.sql is None:
        return {**row, "correct": got.outcome == "refused"}
    want = await gold_rows(pool, case.sql)
    if len(want) > limits.max_rows:
        raise ValueError(f"{case.id}: gold result has {len(want)} rows, over the row cap")
    correct = (
        got.rows is not None
        and not got.rows.truncated
        and same_result(want, got.rows.rows, ordered=case.ordered)
    )
    return {**row, "correct": correct, "gold_rows": len(want)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        kind = "refusal" if r["difficulty"] == "unanswerable" else "execution"
        groups[kind].append(r["correct"])
        if kind == "execution":
            groups[f"difficulty:{r['difficulty']}"].append(r["correct"])
            for tag in r["tags"]:
                groups[f"tag:{tag}"].append(r["correct"])
    # Counts, so nobody has to trust a rounded percentage.
    return {k: {"correct": sum(v), "total": len(v)} for k, v in sorted(groups.items())}


def below(summary: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Replay is deterministic, so any drop is a real change, not noise."""
    return [
        k
        for k, want in baseline.items()
        if k not in summary
        or summary[k]["total"] != want["total"]
        or summary[k]["correct"] < want["correct"]
    ]


async def evaluate(llm: LLM, pool: asyncpg.Pool, cases: list[Case]) -> list[dict[str, Any]]:
    schema = await describe_schema(pool)
    limits = Limits()
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(case: Case) -> dict[str, Any]:
        async with gate:
            return await score_case(case, llm, pool, limits, schema)

    return list(await asyncio.gather(*(one(c) for c in cases)))


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["check", "replay", "live"], required=True)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--model")
    p.add_argument("--recording", type=Path)
    p.add_argument("--budget-cents", type=int, default=50)
    p.add_argument("--first", type=int, help="only the first N questions")
    p.add_argument("--baseline", type=Path, help="fail if any score is below this file's")
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()

    source = meta.git()
    if source["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    cases = load()[: args.first]
    now = datetime.now(UTC)
    stamp = f"{now:%Y-%m-%dT%H%M%SZ}"
    llm: LLM
    if args.mode == "check":
        llm = GoldLLM(cases)
    elif args.mode == "live":
        key = Settings().anthropic_api_key
        if not key:
            sys.exit("set LEDGERLINE_ANTHROPIC_API_KEY in .env")
        claude = ClaudeLLM(key.get_secret_value())
        saved = args.recording or Path(f"results/evals/recording-{stamp}.jsonl")
        budget = RunBudget(args.budget_cents * 10_000)
        llm = BudgetedLLM(RecordingLLM(claude, saved), budget, claude.max_cost)
    elif args.model and args.recording:
        llm = ReplayLLM(args.model, args.recording)
    else:
        p.error("--mode replay needs --model and --recording")

    url = os.environ.get("LEDGERLINE_EVAL_URL", AGENT_URL)
    pool = await create_pool(f"{url}/{args.database}", 1, CONCURRENCY)
    start = time.perf_counter()
    try:
        rows = await evaluate(llm, pool, cases)
    finally:
        await pool.close()

    summary = summarize(rows)
    broken = sum(r["llm_failed"] for r in rows)
    out = Path("results/evals") / f"nl2sql-{args.mode}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "kind": "harness self-check, not an LLM score" if args.mode == "check" else args.mode,
        "timestamp": now.isoformat(),
        "git": source,
        "machine": meta.machine(),
        "params": {
            "mode": args.mode,
            "model": llm.model,
            "database": args.database,
            "effort": EFFORT if args.mode == "live" else None,
            "first": args.first,
        },
        "complete": broken == 0,
        "llm_failures": broken,
        "cost_micro_usd": sum(r["cost_micro_usd"] or 0 for r in rows),
        "seconds": round(time.perf_counter() - start, 1),
        "summary": summary,
        "cases": rows,
    }
    out.write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(summary, indent=2))
    failed = [r for r in rows if not r["correct"]]
    for r in failed:
        print("WRONG", r["id"], r["outcome"], r["error"])
    print("wrote", out)
    if broken:
        print(f"INCOMPLETE: the LLM failed on {broken} questions, so this is not a score")
        return 1
    if args.baseline:
        worse = below(summary, json.loads(args.baseline.read_text()))
        if worse:
            print("BELOW BASELINE:", ", ".join(worse))
            return 1
    # In check mode any miss is a bug in the gold set, guard or scorer.
    return 1 if args.mode == "check" and failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
