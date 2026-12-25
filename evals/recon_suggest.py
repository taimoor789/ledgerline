"""Can the LLM pair up what the matcher couldn't? Compared with a plain rule on the same leftovers.

python -m evals.recon_suggest --mode rule --split dev     # free
python -m evals.recon_suggest --mode live --split test    # costs money
python -m evals.recon_suggest --mode replay --split test --model M --recording FILE
"""

import argparse
import asyncio
import json
import random
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import WRITER, url
from evals.llms import choose
from evals.recon import FROM, SEEDS, TO, Payment, Statement, alike, make, payments, pick
from ledgerline.agent.claude import EFFORT
from ledgerline.agent.reconcile import Leftovers, leftovers, suggest
from ledgerline.recon.statements import reconcile


def grade(
    pairs: list[tuple[int, int]], statement: Statement, paid: list[Payment], left: Leftovers
) -> dict[str, int]:
    same = alike(paid)
    open_entries = {same.get(e.id, e.id) for e in left.entries}
    truth = {
        e.line + 1: same[e.entry_id]
        for e in statement.errors
        if e.kind == "amount_off" and e.line is not None and e.entry_id is not None
    }
    lines = {x.id for x in left.lines}
    possible = sum(n in lines and entry in open_entries for n, entry in truth.items())
    right = sum(truth.get(n) == same.get(e, e) for n, e in pairs)
    return {"possible": possible, "right": right, "wrong": len(pairs) - right}


async def collect(
    database: str, split: str, accounts: int
) -> list[tuple[int, Statement, list[Payment], Leftovers]]:
    """The leftovers of each statement. Nothing is kept in the database."""
    seed = SEEDS[split]
    admin = await asyncpg.connect(url(database))
    writer = await asyncpg.connect(url(database, WRITER))
    for typ in ("json", "jsonb"):
        await writer.set_type_codec(
            typ, encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )
    out = []
    try:
        for a in await pick(admin, seed, accounts):
            paid = await payments(admin, a)
            statement = make(random.Random(seed * 10**9 + a), paid, FROM, TO)  # noqa: S311
            t = writer.transaction()
            await t.start()
            try:
                made = await reconcile(
                    writer, account_id=a, period_from=FROM, period_to=TO, lines=statement.lines
                )
                left = await leftovers(writer, made["statement_id"])
            finally:
                await t.rollback()
            assert left is not None
            if left.lines:
                out.append((a, statement, paid, left))
    finally:
        await admin.close()
        await writer.close()
    return out


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["count", "live", "replay"], required=True)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--split", choices=list(SEEDS), default="dev")
    p.add_argument("--accounts", type=int, default=200)
    p.add_argument("--model")
    p.add_argument("--recording", type=Path)
    p.add_argument("--budget-cents", type=int, default=10)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()
    source = meta.git()
    if source["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    now = datetime.now(UTC)
    stamp = f"{now:%Y-%m-%dT%H%M%SZ}"
    llm = None
    if args.mode != "count":
        try:
            llm = choose(args.mode, args.model, args.recording, args.budget_cents, stamp)
        except ValueError as e:
            p.error(str(e))

    found = await collect(args.database, args.split, args.accounts)
    rows: list[dict[str, Any]] = []
    for account, statement, paid, left in found:
        row: dict[str, Any] = {
            "account_id": account,
            "lines": len(left.lines),
            "entries": len(left.entries),
            "possible": grade([], statement, paid, left)["possible"],
        }
        if llm:
            s = await suggest(left, llm)
            pairs = [(x["line"], x["entry"]) for x in s.pairs]
            row |= {
                "llm": grade(pairs, statement, paid, left),
                "outcome": s.outcome,
                "error": s.error,
                "llm_failed": s.llm_failed,
                "cost_micro_usd": s.cost_micro_usd or 0,
                "pairs": s.pairs,
                "summary": s.summary,
            }
        rows.append(row)
    summary: dict[str, Any] = {
        "statements_with_leftovers": len(rows),
        "lines": sum(r["lines"] for r in rows),
        "possible": sum(r["possible"] for r in rows),
    }
    broken = sum(r.get("llm_failed", False) for r in rows)
    if llm:
        summary["llm"] = {k: sum(r["llm"][k] for r in rows) for k in ("right", "wrong")}
        summary["answered"] = sum(r["outcome"] == "answered" for r in rows)
    report = {
        "timestamp": now.isoformat(),
        "git": source,
        "machine": meta.machine(),
        "params": {
            "mode": args.mode, "model": llm.model if llm else None,
            "effort": EFFORT if args.mode == "live" else None, "database": args.database,
            "split": args.split, "accounts": args.accounts,
        },
        "complete": broken == 0,
        "cost_micro_usd": sum(r.get("cost_micro_usd", 0) for r in rows),
        "summary": summary,
        "cases": rows,
    }  # fmt: skip
    out = Path("results/evals") / f"recon-suggest-{args.mode}-{args.split}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps(summary, indent=2))
    print("wrote", out)
    if broken:
        print(f"INCOMPLETE: the LLM failed on {broken} statements, so this is not a score")
        return 1
    if args.baseline:
        want = json.loads(args.baseline.read_text())["llm"]
        got = summary["llm"]
        if got["right"] < want["right"] or got["wrong"] > want["wrong"]:
            print("BELOW BASELINE")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
