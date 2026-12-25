"""Reconcile made-up bank statements with planted errors, and score what was caught.

  python -m evals.recon --split dev      # tune on these accounts
  python -m evals.recon --split test     # report these

Statements are built from the ledger, roughened the way real ones are (settlement delays, missing
names), and then broken on purpose. The answer key never enters the database. Everything runs in
a transaction that is rolled back.
"""

import argparse
import asyncio
import json
import random
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from bench import meta
from bench.ingest import WRITER, url
from ledgerline.db import Conn, create_pool
from ledgerline.recon.match import EXACT, PASSES
from ledgerline.recon.statements import Line, reconcile

FROM, TO = date(2022, 9, 1), date(2022, 9, 10)
SEEDS = {"dev": 1, "test": 2}
ERRORS = ("missing", "duplicated", "amount_off", "date_shifted", "unknown_party")
FINE = ("matched", "in_transit")
ERROR_PERCENT = 8
# A cheque or cash line doesn't say who the other side was.
NAMELESS = ("Cheque", "Cash")
METHODS = {"matcher": PASSES, "exact_only": EXACT}


@dataclass(frozen=True)
class Payment:
    entry_id: int
    day: date
    amount: int  # signed from this account's side
    party: str
    format: str


@dataclass(frozen=True)
class Error:
    kind: str
    entry_id: int | None = None  # the payment it was done to
    line: int | None = None  # index of the line it left behind


@dataclass
class Statement:
    lines: list[Line]
    errors: list[Error]


def _describe(rng: random.Random, p: Payment) -> str:
    way = "IN" if p.amount > 0 else "OUT"
    if p.format in NAMELESS:
        return f"{p.format.upper()} {way}"
    short = rng.random() < 0.25
    name = ".." + p.party.split("-")[-1][-4:] if short else p.party
    return f"{p.format.upper()} {way} A/C {name}"


def _wrong(rng: random.Random, amount: int) -> int:
    """A typing slip, a fee taken off, or a decimal point in the wrong place."""
    size, sign = abs(amount), 1 if amount > 0 else -1
    digits = str(size)
    swaps = [
        i for i in range(len(digits) - 1) if digits[i] != digits[i + 1] and digits[i + 1] > "0"
    ]
    options = [size * 10]
    if swaps:
        i = rng.choice(swaps)
        options += [int(digits[:i] + digits[i + 1] + digits[i] + digits[i + 2 :])] * 2
    if size > 5_000:
        options += [size - rng.randint(100, 2_500)] * 2
    return sign * rng.choice(options)


def make(rng: random.Random, payments: list[Payment], start: date, end: date) -> Statement:
    built: list[tuple[date, float, Line, Error | None]] = []
    errors: list[Error] = []

    def put(on: date, amount: int, text: str, error: Error | None = None) -> None:
        built.append((on, rng.random(), Line(on, amount, text), error))

    for p in payments:
        posted = p.day + timedelta(days=rng.choices([0, 1, 2], [60, 30, 10])[0])
        text = _describe(rng, p)
        kind = rng.choice(ERRORS) if rng.randrange(100) < ERROR_PERCENT else None
        if kind == "missing":
            errors.append(Error(kind, p.entry_id))
            continue
        if kind == "unknown_party":
            # A payment the ledger never made, next to a real one.
            who = f"{rng.randrange(10**6):06d}-9{rng.randrange(16**8):08X}"
            amount = rng.choice([1, -1]) * rng.randint(500, 500_000)
            way = "IN" if amount > 0 else "OUT"
            put(min(posted, end), amount, f"WIRE {way} A/C {who}", Error(kind))
        if kind == "date_shifted":
            late = p.day + timedelta(days=rng.randint(4, 9))
            if late <= end:
                put(late, p.amount, text, Error(kind, p.entry_id))
                continue
        if posted > end:
            continue  # it will be on the next statement
        if kind == "amount_off":
            put(posted, _wrong(rng, p.amount), text, Error(kind, p.entry_id))
            continue
        put(posted, p.amount, text)
        if kind == "duplicated":
            again = min(posted + timedelta(days=rng.randint(0, 1)), end)
            put(again, p.amount, text, Error(kind, p.entry_id))
    built.sort(key=lambda b: (b[0], b[1]))
    for i, (*_, error) in enumerate(built):
        if error:
            errors.append(Error(error.kind, error.entry_id, i))
    return Statement([b[2] for b in built], errors)


def alike(payments: list[Payment]) -> dict[int, int]:
    """Entry to the first one with the same amount and party. Nobody can tell these apart: if one
    of three identical payments is missing, naming any of the three is right."""
    first: dict[tuple[int, str], int] = {}
    return {p.entry_id: first.setdefault((p.amount, p.party), p.entry_id) for p in payments}


def key(kind: str, entry_id: int | None, line: int | None) -> tuple[str, int | None, int | None]:
    # The same goes for the two copies of a duplicate.
    return kind, entry_id, None if kind == "duplicated" else line


def score(
    statement: Statement, results: list[dict[str, Any]], same: dict[int, int]
) -> dict[str, Any]:
    def group(entry_id: int | None) -> int | None:
        return None if entry_id is None else same.get(entry_id, entry_id)

    results = [{**r, "entry_id": group(r["entry_id"])} for r in results]
    entry_at = {r["line"]: r["entry_id"] for r in results if r["line"] is not None}
    flagged = [r for r in results if r["status"] not in FINE]
    said = Counter(
        key(
            r["status"],
            entry_at.get(r["duplicate_of"]) if r["status"] == "duplicated" else r["entry_id"],
            r["line"],
        )
        for r in flagged
    )
    lines = {r["line"] for r in flagged if r["line"] is not None}
    entries = {r["entry_id"] for r in flagged if r["entry_id"] is not None}
    planted, exact, noticed = Counter[str](), Counter[str](), Counter[str]()
    misses = []
    for e in statement.errors:
        planted[e.kind] += 1
        k = key(e.kind, group(e.entry_id), e.line)
        if said[k]:
            said[k] -= 1
            exact[e.kind] += 1
            noticed[e.kind] += 1
            continue
        noticed[e.kind] += e.line in lines or group(e.entry_id) in entries
        misses.append(asdict(e))
    # One error can explain at most one flagged line and one flagged entry.
    lines_ok: Counter[int | None] = Counter(e.line for e in statement.errors if e.line is not None)
    entries_ok: Counter[int | None] = Counter(
        group(e.entry_id) for e in statement.errors if e.entry_id is not None
    )
    copies_ok: Counter[int | None] = Counter(
        group(e.entry_id) for e in statement.errors if e.kind == "duplicated"
    )
    false = Counter[str]()
    for r in flagged:
        pool: Counter[int | None] = lines_ok
        at: int | None = r["line"]
        if r["line"] is None or not pool[at]:
            pool, at = entries_ok, r["entry_id"]
            if r["status"] == "duplicated":
                pool, at = copies_ok, entry_at.get(r["duplicate_of"])
        if pool[at]:
            pool[at] -= 1
        else:
            false[r["status"]] += 1
    return {
        "planted": planted,
        "exact": exact,
        "noticed": noticed,
        "flagged": Counter(r["status"] for r in flagged),
        "false_alarms": false,
        "misses": misses,
    }


RESULTS = """
    SELECT r.status, l.line_no - 1 AS line, r.entry_id, d.line_no - 1 AS duplicate_of
    FROM ledger.recon_results r
    LEFT JOIN ledger.bank_statement_lines l ON l.id = r.line_id
    LEFT JOIN ledger.bank_statement_lines d ON d.id = r.duplicate_of
    WHERE r.statement_id = $1 ORDER BY r.id
"""


async def pick(conn: Conn, seed: int, n: int) -> list[int]:
    """Accounts with 20 to 200 payments. Odd ids are dev, even ids are test: never both."""
    rows = await conn.fetch(
        """
        WITH c AS (
          SELECT from_account_id AS id FROM agent.payments
          WHERE occurred_at >= $1::date AND occurred_at < $2::date + 1
            AND from_account_id <> to_account_id
          UNION ALL
          SELECT to_account_id FROM agent.payments
          WHERE occurred_at >= $1::date AND occurred_at < $2::date + 1
            AND from_account_id <> to_account_id
        )
        SELECT id FROM c WHERE id % 2 = $3 GROUP BY id
        HAVING count(*) BETWEEN 20 AND 200 ORDER BY id
        """,
        FROM,
        TO,
        seed % 2,
    )
    ids = [int(r["id"]) for r in rows]
    return sorted(random.Random(seed).sample(ids, min(n, len(ids))))


async def payments(conn: Conn, account: int) -> list[Payment]:
    """Read through the agent's view, not the matcher's own query."""
    rows = await conn.fetch(
        """
        SELECT p.entry_id, (p.occurred_at AT TIME ZONE 'UTC')::date AS day, p.payment_format,
               CASE WHEN p.to_account_id = $1 THEN p.received_minor ELSE -p.sent_minor END
                 AS amount,
               coalesce(a.bank || '-', '') || a.account_number AS party
        FROM agent.payments p
        JOIN agent.accounts a ON a.account_id =
          CASE WHEN p.to_account_id = $1 THEN p.from_account_id ELSE p.to_account_id END
        WHERE $1 IN (p.from_account_id, p.to_account_id) AND p.from_account_id <> p.to_account_id
          AND p.occurred_at >= $2::date AND p.occurred_at < $3::date + 1
        ORDER BY p.entry_id
        """,
        account,
        FROM,
        TO,
    )
    return [
        Payment(r["entry_id"], r["day"], r["amount"], r["party"], r["payment_format"] or "WIRE")
        for r in rows
    ]


async def run(
    pool: asyncpg.Pool, account: int, statement: Statement, method: str
) -> tuple[list[dict[str, Any]], float]:
    async with pool.acquire() as conn:
        t = conn.transaction()
        await t.start()
        try:
            began = time.perf_counter()
            made = await reconcile(
                conn, account_id=account, period_from=FROM, period_to=TO,
                lines=statement.lines, passes=METHODS[method],
            )  # fmt: skip
            ms = (time.perf_counter() - began) * 1000
            rows = await conn.fetch(RESULTS, made["statement_id"])
        finally:
            await t.rollback()
    return [dict(r) for r in rows], ms


def summarize(scores: list[dict[str, Any]]) -> dict[str, Any]:
    def total(name: str) -> Counter[str]:
        return sum((s[name] for s in scores), Counter[str]())

    planted, exact, noticed = total("planted"), total("exact"), total("noticed")
    return {
        "planted": planted.total(),
        "caught_and_named": exact.total(),
        "caught_any_way": noticed.total(),
        "flagged": total("flagged").total(),
        "false_alarms": total("false_alarms").total(),
        "by_kind": {
            k: {"planted": planted[k], "caught_and_named": exact[k], "caught_any_way": noticed[k]}
            for k in ERRORS
        },
        "flagged_as": dict(sorted(total("flagged").items())),
        "false_alarms_as": dict(sorted(total("false_alarms").items())),
    }


def below(got: dict[str, Any], want: dict[str, Any]) -> list[str]:
    worse = [k for k in ("caught_and_named", "caught_any_way") if got[k] < want[k]]
    return worse + ["false_alarms"] * (got["false_alarms"] > want["false_alarms"])


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--split", choices=list(SEEDS), default="dev")
    p.add_argument("--accounts", type=int, default=200)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--allow-dirty", action="store_true")
    args = p.parse_args()
    source = meta.git()
    if source["dirty"] and not args.allow_dirty:
        sys.exit("working tree is dirty; commit first or pass --allow-dirty")

    seed = SEEDS[args.split]
    pool = await create_pool(url(args.database, WRITER), 1, 4)
    admin = await asyncpg.connect(url(args.database))
    try:
        accounts = await pick(admin, seed, args.accounts)
        paid = [await payments(admin, a) for a in accounts]
        made = [
            # Seeded per account, so adding accounts doesn't change the others.
            make(random.Random(seed * 10**9 + a), ps, FROM, TO)
            for a, ps in zip(accounts, paid, strict=True)
        ]
        summary: dict[str, Any] = {}
        cases: dict[str, Any] = {}
        for method in METHODS:
            gate = asyncio.Semaphore(4)

            async def one(i: int, method: str = method, gate: asyncio.Semaphore = gate) -> Any:
                async with gate:
                    return await run(pool, accounts[i], made[i], method)

            done = await asyncio.gather(*(one(i) for i in range(len(accounts))))
            scores = [
                score(s, results, alike(ps))
                for s, ps, (results, _) in zip(made, paid, done, strict=True)
            ]
            times = sorted(ms for _, ms in done)
            summary[method] = summarize(scores) | {
                "ms_median": round(times[len(times) // 2], 1),
                "ms_max": round(times[-1], 1),
            }
            cases[method] = [
                {"account_id": a, "misses": s["misses"], "false_alarms": s["false_alarms"]}
                for a, s in zip(accounts, scores, strict=True)
                if s["misses"] or s["false_alarms"]
            ]
    finally:
        await admin.close()
        await pool.close()
    now = datetime.now(UTC)
    report = {
        "timestamp": now.isoformat(),
        "git": source,
        "machine": meta.machine(),
        "params": {
            "database": args.database, "split": args.split, "seed": seed,
            "statements": len(accounts), "lines": sum(len(s.lines) for s in made),
            "from": str(FROM), "to": str(TO), "error_percent": ERROR_PERCENT,
        },
        "summary": summary,
        "cases": cases,
    }  # fmt: skip
    out = Path("results/evals") / f"recon-{args.split}-{now:%Y-%m-%dT%H%M%SZ}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps({"params": report["params"], "summary": summary}, indent=2))
    print("wrote", out)
    if args.baseline:
        worse = below(summary["matcher"], json.loads(args.baseline.read_text()))
        if worse:
            print("BELOW BASELINE:", ", ".join(worse))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
