"""Score the ranking against the laundering labels, and check the LLM's reports.

  python -m evals.investigations --mode rules                 # free
  python -m evals.investigations --mode live --split test     # costs money
  python -m evals.investigations --mode replay --model M --recording FILE

The labels are read here, by the scorer, over an admin connection. The agent can't see them.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import url
from evals.llms import choose
from evals.rings import START, UNTIL, rings
from evals.run import AGENT_URL
from ledgerline.agent import rules
from ledgerline.agent.claude import EFFORT
from ledgerline.agent.investigate import Investigated, investigate
from ledgerline.agent.llm import LLM
from ledgerline.agent.lookups import Scope
from ledgerline.db import create_pool

CASES = Path(__file__).parent / "investigations.jsonl"
KS = (5, 10)
CONCURRENCY = 2


def ach_only(r: Investigated) -> list[int]:
    """Nearly all labelled laundering here is ACH, a quirk of the generator. This rule shows how
    far that alone gets, so nobody mistakes the quirk for detective work."""
    hits = {f.account_id: 0 for f in r.candidates}
    for e in r.edges:
        for a in (e["from_account_id"], e["to_account_id"]):
            if a in hits and e["payment_format"] == "ACH":
                hits[a] += 1
    return sorted(hits, key=lambda a: (-hits[a], a))


def closest(r: Investigated) -> list[int]:
    """No judgement at all: nearest accounts first."""
    return [f.account_id for f in sorted(r.candidates, key=lambda f: (f.distance, f.account_id))]


METHODS: dict[str, Callable[[Investigated], list[int]]] = {
    "rules": lambda r: r.ranking,
    "closest_first": closest,
    "ach_only": ach_only,
}


def hits(ranking: list[int], ring: set[int], k: int) -> int:
    return len(set(ranking[:k]) & ring)


async def score_case(
    case: dict[str, str], llm: LLM | None, agent: asyncpg.Pool, truth: dict[str, Any]
) -> dict[str, Any]:
    start = truth["ids"][case["account"]]
    r = await investigate(start, llm=llm, pool=agent, scope=Scope(START, UNTIL))
    assert r is not None
    ring = truth["ring_of"].get(start, set()) - {start}
    candidates = {f.account_id for f in r.candidates}
    row: dict[str, Any] = {
        **case,
        "account_id": start,
        "ring_others": len(ring),
        "candidates": len(candidates),
        "connected": r.connected,
        "ring_in_candidates": len(ring & candidates),
        "hits": {m: {str(k): hits(rank(r), ring, k) for k in KS} for m, rank in METHODS.items()},
        # The most any ranking of these candidates could get.
        "best": {str(k): min(k, len(ring & candidates)) for k in KS},
        "suspicious": r.suspicious,
        "outcome": r.outcome,
        "error": r.error,
        "llm_failed": r.llm_failed,
        "llm_calls": r.llm_calls,
        "lookups": len(r.lookups),
        "input_tokens": r.input_tokens,
        "output_tokens": r.output_tokens,
        "cost_micro_usd": r.cost_micro_usd,
        "latency_ms": r.latency_ms,
        "lookup_ms": sum(q.ms for q in r.lookups),
        "rules_scores": {f.account_id: rules.score(f) for f in r.candidates},
    }
    if r.report:
        row |= {
            "report": r.report,
            "unsupported_numbers": r.unsupported_numbers,
        }
    return row


def summarize(rows: list[dict[str, Any]], with_llm: bool) -> dict[str, Any]:
    bad = [r for r in rows if r["kind"] == "laundering"]
    good = [r for r in rows if r["kind"] == "innocent"]
    out: dict[str, Any] = {
        "laundering_cases": len(bad),
        "innocent_cases": len(good),
        "best_possible_hits": {str(k): sum(r["best"][str(k)] for r in bad) for k in KS},
        "ring_members_total": sum(r["ring_others"] for r in bad),
    }
    for m in METHODS:
        # precision@k = hits / (k x cases); recall@k = hits / ring_members_total.
        out[m] = {
            str(k): {"hits": sum(r["hits"][m][str(k)] for r in bad), "out_of": k * len(bad)}
            for k in KS
        }
    out["rules"]["flagged"] = {
        "laundering": sum(r["suspicious"] for r in bad),
        "innocent": sum(r["suspicious"] for r in good),
    }
    if with_llm:
        done = [r for r in rows if r["outcome"] == "answered"]
        out["reports"] = {
            "finished": len(done),
            "total": len(rows),
            "with_unsupported_numbers": sum(bool(r["unsupported_numbers"]) for r in done),
        }
    return out


def below(summary: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Counts may rise, never fall. False alarms are the other way round."""
    got, want = summary["rules"], baseline["rules"]
    worse = [f"rules@{k}" for k in map(str, KS) if got[k]["hits"] < want[k]["hits"]]
    if got["flagged"]["laundering"] < want["flagged"]["laundering"]:
        worse.append("detection")
    if got["flagged"]["innocent"] > want["flagged"]["innocent"]:
        worse.append("false alarms")
    if "reports" in summary:
        if summary["reports"]["finished"] < baseline["reports"]["finished"]:
            worse.append("finished reports")
        numbers = "with_unsupported_numbers"
        if summary["reports"][numbers] > baseline["reports"][numbers]:
            worse.append("unsupported numbers")
    return worse


async def load_truth(database: str) -> dict[str, Any]:
    conn = await asyncpg.connect(url(database))
    try:
        ring_of = {a: ring for ring in await rings(conn) for a in ring}
        found = await conn.fetch("SELECT id, external_ref FROM ledger.accounts")
    finally:
        await conn.close()
    return {"ring_of": ring_of, "ids": {r["external_ref"]: r["id"] for r in found}}


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["rules", "replay", "live"], required=True)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--cases", type=Path, default=CASES)
    p.add_argument("--split", choices=["dev", "test"], default="dev")
    p.add_argument("--first", type=int)
    p.add_argument("--model")
    p.add_argument("--recording", type=Path)
    p.add_argument("--budget-cents", type=int, default=50)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()

    source = meta.git()
    if source["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")
    now = datetime.now(UTC)
    stamp = f"{now:%Y-%m-%dT%H%M%SZ}"
    llm = None
    if args.mode != "rules":
        try:
            llm = choose(args.mode, args.model, args.recording, args.budget_cents, stamp)
        except ValueError as e:
            p.error(str(e))
    cases = [json.loads(line) for line in args.cases.read_text().splitlines()]
    cases = [c for c in cases if c["split"] == args.split][: args.first]
    truth = await load_truth(args.database)
    agent = await create_pool(
        f"{os.environ.get('LEDGERLINE_EVAL_URL', AGENT_URL)}/{args.database}", 1, CONCURRENCY
    )
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(case: dict[str, str]) -> dict[str, Any]:
        async with gate:
            return await score_case(case, llm, agent, truth)

    began = time.perf_counter()
    try:
        rows = list(await asyncio.gather(*(one(c) for c in cases)))
    finally:
        await agent.close()
    summary = summarize(rows, llm is not None)
    broken = sum(r["llm_failed"] for r in rows)
    report = {
        "timestamp": now.isoformat(),
        "git": source,
        "machine": meta.machine(),
        "params": {
            "mode": args.mode,
            "model": llm.model if llm else None,
            "effort": EFFORT if args.mode == "live" else None,
            "database": args.database,
            "cases": str(args.cases),
            "split": args.split,
            "first": args.first,
            "data_until": UNTIL.isoformat(),
        },
        "complete": broken == 0,
        "llm_failures": broken,
        "cost_micro_usd": sum(r["cost_micro_usd"] or 0 for r in rows),
        "seconds": round(time.perf_counter() - began, 1),
        "summary": summary,
        "cases": rows,
    }
    out = Path("results/evals") / f"{args.cases.stem}-{args.mode}-{args.split}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(summary, indent=2))
    print("wrote", out)
    if broken:
        print(f"INCOMPLETE: the LLM failed on {broken} cases, so this is not a score")
        return 1
    if args.baseline:
        worse = below(summary, json.loads(args.baseline.read_text()))
        if worse:
            print("BELOW BASELINE:", ", ".join(worse))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
