"""Ground truth: accounts joined by labelled laundering payments form a ring.

  python -m evals.rings --database ledgerline_aml > evals/investigations.jsonl

Picks one start account per ring, plus innocent accounts with a similar number of
counterparties. A ring is only ever in one split, so tuning can't leak into the test score.
"""

import argparse
import asyncio
import json
import random
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime

import asyncpg

from bench.ingest import url

START = datetime(2022, 9, 1, tzinfo=UTC)
# After this day about 60% of payments are laundering, against 0.1% before. Any method would
# look good on that tail, so nothing after it is used.
UNTIL = datetime(2022, 9, 11, tzinfo=UTC)

_LABELLED = """
SELECT DISTINCT p.from_account_id AS a, p.to_account_id AS b
FROM ingest.aml_transactions t JOIN agent.payments p ON p.entry_id = t.entry_id
WHERE t.is_laundering AND p.from_account_id <> p.to_account_id
  AND p.occurred_at >= $1 AND p.occurred_at < $2
ORDER BY 1, 2
"""

_COUNTERPARTIES = """
SELECT a AS id, count(DISTINCT b) AS n FROM (
  SELECT from_account_id AS a, to_account_id AS b FROM agent.payments
  WHERE from_account_id <> to_account_id AND occurred_at >= $1 AND occurred_at < $2
  UNION ALL
  SELECT to_account_id, from_account_id FROM agent.payments
  WHERE from_account_id <> to_account_id AND occurred_at >= $1 AND occurred_at < $2
) x GROUP BY a ORDER BY a
"""


def join(pairs: Iterable[tuple[int, int]]) -> list[set[int]]:
    parent: dict[int, int] = {}

    def root(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[root(a)] = root(b)
    groups: dict[int, set[int]] = defaultdict(set)
    for x in list(parent):
        groups[root(x)].add(x)
    return sorted(groups.values(), key=min)


async def rings(conn: asyncpg.Connection) -> list[set[int]]:
    return join([(r["a"], r["b"]) for r in await conn.fetch(_LABELLED, START, UNTIL)])


async def pick(
    conn: asyncpg.Connection, *, dev: int, test: int, controls: int, sizes: range, seed: int
) -> list[dict[str, str]]:
    """`controls` is how many innocent accounts there are per 10 laundering ones."""
    rng = random.Random(seed)  # noqa: S311
    found = await rings(conn)
    dirty = set().union(*found)
    counts = {r["id"]: r["n"] for r in await conn.fetch(_COUNTERPARTIES, START, UNTIL)}
    by_count: dict[int, list[int]] = defaultdict(list)
    for a, n in counts.items():
        if a not in dirty:
            by_count[n].append(a)
    usable = [r for r in found if len(r) in sizes]
    rng.shuffle(usable)
    if len(usable) < dev + test:
        raise ValueError(f"only {len(usable)} rings")
    refs = {
        r["id"]: r["external_ref"]
        for r in await conn.fetch("SELECT id, external_ref FROM ledger.accounts")
    }
    out = []
    used: set[int] = set()
    for i, ring in enumerate(usable[: dev + test]):
        split = "dev" if i < dev else "test"
        start = rng.choice(sorted(ring))
        out.append({"account": refs[start], "kind": "laundering", "split": split})
        if i % 10 < controls:
            near = min(by_count, key=lambda n: (abs(n - counts[start]), n))
            twin = rng.choice([a for a in by_count[near] if a not in used] or by_count[near])
            used.add(twin)
            out.append({"account": refs[twin], "kind": "innocent", "split": split})
    return out


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--dev", type=int, default=40)
    p.add_argument("--test", type=int, default=40)
    p.add_argument("--controls", type=int, default=5)
    p.add_argument("--smallest", type=int, default=5)
    p.add_argument("--largest", type=int, default=50)
    p.add_argument("--seed", type=int, default=5)
    args = p.parse_args()
    conn = await asyncpg.connect(url(args.database))
    try:
        sizes = range(args.smallest, args.largest + 1)
        picked = await pick(
            conn, dev=args.dev, test=args.test, controls=args.controls, sizes=sizes, seed=args.seed
        )
    finally:
        await conn.close()
    for i, row in enumerate(picked, 1):
        print(json.dumps({"id": f"i{i:03d}", **row}))


if __name__ == "__main__":
    asyncio.run(main())
