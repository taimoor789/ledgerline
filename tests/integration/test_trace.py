"""trace_funds against a plain Python version of the same rules."""

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from ledgerline.agent.lookups import Book, Scope, TooSlow
from ledgerline.db import create_pool
from ledgerline.ingest.aml import ingest
from tests.aml_model import Row, minor, write_csv
from tests.conftest import Db

pytestmark = pytest.mark.db

T0 = datetime(2022, 9, 1)
START, UNTIL = datetime(2022, 9, 1, tzinfo=UTC), datetime(2022, 9, 8, tzinfo=UTC)


def pay(src: str, dst: str, hours: float, amount: int = 1000, laundering: bool = False) -> Row:
    return Row(
        ts=T0 + timedelta(hours=hours), from_bank="001", from_account=src, to_bank="001",
        to_account=dst, paid=Decimal(amount), pay_currency="US Dollar", received=Decimal(amount),
        recv_currency="US Dollar", laundering=laundering,
    )  # fmt: skip


async def load(db: Db, path: Path, rows: list[Row]) -> None:
    pool = await create_pool(db.writer, 1, 1)
    async with pool.acquire() as conn:
        await ingest(conn, write_csv(path / "t.csv", rows))
    await pool.close()


async def ids(pool: asyncpg.Pool) -> dict[str, int]:
    rows = await pool.fetch("SELECT account_id, account_number FROM agent.accounts")
    return {r["account_number"]: r["account_id"] for r in rows}


def model(rows: list[Row], seed: str, out: bool, s: Scope) -> dict[tuple[Any, ...], int]:
    """Nearest hop per payment, exploring payment by payment."""

    def near(r: Row) -> str:
        return r.from_account if out else r.to_account

    def far(r: Row) -> str:
        return r.to_account if out else r.from_account

    usable = [
        (i, r)
        for i, r in enumerate(rows)
        if r.from_account != r.to_account
        and s.start <= r.ts.replace(tzinfo=UTC) < s.until
        and minor(r.paid, "USD") >= s.min_amount
    ]
    level = [(i, r) for i, r in usable if near(r) == seed]
    level = sorted(level, key=lambda x: -x[1].paid)[: s.first]
    best = {i: 1 for i, _ in level}
    for hop in range(2, s.depth + 1):
        found: dict[int, Row] = {}
        for _, r in level:
            if far(r) == seed:
                continue
            sign = 1 if out else -1
            nxt = [
                (j, n)
                for j, n in usable
                if near(n) == far(r) and timedelta(0) < sign * (n.ts - r.ts) <= s.window
            ]
            if len(nxt) <= s.fanout:
                found.update(nxt)
        level = list(found.items())
        for i in found:
            best.setdefault(i, hop)
    key = [(r.ts, r.from_account, r.to_account, minor(r.paid, "USD")) for r in rows]
    return {key[i]: hop for i, hop in best.items()}


@pytest.mark.parametrize("seed", range(4))
async def test_matches_the_model(
    db: Db, agent_pool: asyncpg.Pool, clean: None, tmp_path: Path, seed: int
) -> None:
    rng = random.Random(seed)
    names = [f"A{i}" for i in range(25)]
    # Distinct amounts, so payments can be told apart and the seed's cap has no ties.
    amounts = rng.sample(range(1, 5000), 300)
    rows = [pay(rng.choice(names), rng.choice(names), rng.randint(0, 200), a) for a in amounts]
    await load(db, tmp_path, rows)
    name = {v: k for k, v in (await ids(agent_pool)).items()}
    of = {v: k for k, v in name.items()}
    compared = 0
    for scope in (
        Scope(START, UNTIL, depth=1),
        Scope(START, UNTIL, depth=3, window=timedelta(hours=30)),
        Scope(START, UNTIL, depth=5, window=timedelta(hours=12), min_amount=100_000),
        Scope(START, UNTIL, depth=4, window=timedelta(hours=40), fanout=2, first=3),
    ):
        book = Book(agent_pool, scope)
        for start in names[:6]:
            for out in (True, False):
                got = await book.trace(of[start], "out" if out else "in")
                as_model = {
                    (
                        e["occurred_at"].replace(tzinfo=None), name[e["from_account_id"]],
                        name[e["to_account_id"]], e["sent_minor"],
                    ): e["depth"]
                    for e in got
                }  # fmt: skip
                assert len(as_model) == len(got)
                assert as_model == model(rows, start, out, scope)
                compared += len(got)
    assert compared > 200


async def test_time_order_cycles_and_hubs(
    db: Db, agent_pool: asyncpg.Pool, clean: None, tmp_path: Path
) -> None:
    rows = [
        pay("S", "B", 1), pay("B", "C", 2), pay("C", "S", 3),  # round trip
        pay("S", "D", 4),  # after the trip: tracing must not carry on through S
        pay("B", "EARLY", 0.5),  # left B before the money arrived
        pay("B", "LATE", 90),  # outside the window
        pay("S", "HUB", 5),
        *[pay("HUB", f"H{i}", 6) for i in range(30)],
    ]  # fmt: skip
    await load(db, tmp_path, rows)
    of = await ids(agent_pool)
    got = await Book(agent_pool, Scope(START, UNTIL)).trace(of["S"], "out")
    edges = {(e["from_account_id"], e["to_account_id"]): e for e in got}
    assert edges.keys() == {
        (of[a], of[b]) for a, b in [("S", "B"), ("B", "C"), ("C", "S"), ("S", "D"), ("S", "HUB")]
    }
    assert [e["returns_to_start"] for e in got].count(True) == 1
    assert edges[of["C"], of["S"]]["returns_to_start"]


async def test_limits_are_enforced(agent_pool: asyncpg.Pool) -> None:
    call = "SELECT * FROM agent.trace_funds(1, $1, $2, '1 day', 0, now(), now(), $3, 1)"
    for args in (("out", 6, 5), ("out", 0, 5), ("out", 2, 201), ("sideways", 2, 5)):
        with pytest.raises(asyncpg.InvalidParameterValueError):
            await agent_pool.fetch(call, *args)
    with pytest.raises(TooSlow):
        await Book(agent_pool, Scope(START, UNTIL, timeout_ms=50)).fetch("SELECT pg_sleep(5)")
