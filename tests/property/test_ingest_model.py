"""Random IBM-style files load exactly as a row-by-row model says, and read back correctly."""

import asyncio
import tempfile
from collections import defaultdict
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ledgerline.db import Conn, create_pool
from ledgerline.ingest.aml import ingest
from ledgerline.ledger import queries
from ledgerline.ledger.consistency import find_violations
from tests.aml_model import EXPONENT, Row, expect, in_ledger_order, minor, write_csv
from tests.conftest import Db, truncate_sql

pytestmark = pytest.mark.db

T0 = datetime(2022, 9, 1, tzinfo=UTC)
CURRENCIES = ["US Dollar", "Euro", "Bitcoin", "Yen"]
CODES = {"US Dollar": "USD", "Euro": "EUR", "Bitcoin": "BTC", "Yen": "JPY"}


def amount(currency: str) -> st.SearchStrategy[Decimal]:
    exp = EXPONENT[CODES[currency]]
    return st.integers(1, 10**6).map(lambda n: Decimal(n).scaleb(-exp))


@st.composite
def rows(draw: st.DrawFn) -> Row:
    banks, accts = st.sampled_from(["1", "2"]), st.sampled_from(["A", "B", "C"])
    pay = draw(st.sampled_from(CURRENCIES))
    recv = draw(st.sampled_from(CURRENCIES))
    paid = draw(amount(pay))
    return Row(
        # Few distinct minutes, so many rows share a timestamp.
        ts=T0 + timedelta(minutes=draw(st.integers(0, 3)) * 720),
        from_bank=draw(banks),
        from_account=draw(accts),
        to_bank=draw(banks),
        to_account=draw(accts),
        paid=paid,
        pay_currency=pay,
        received=paid if pay == recv else draw(amount(recv)),
        recv_currency=recv,
        laundering=draw(st.booleans()),
    )


def run[T](loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, T]) -> T:
    return loop.run_until_complete(coro)


async def ids_by_ref(conn: Conn) -> dict[str, int]:
    return {r[0]: r[1] for r in await conn.fetch("SELECT external_ref, id FROM ledger.accounts")}


async def check_never_negative(conn: Conn) -> None:
    """Replay postings in ledger order: no customer account ever dips below zero."""
    rows = await conn.fetch(
        """
        SELECT p.account_id, p.entry_id, sum(p.amount) AS raw
        FROM ledger.postings p JOIN ledger.accounts a ON a.id = p.account_id
        WHERE a.type = 'liability'
        GROUP BY p.account_id, p.effective_at, p.entry_id
        ORDER BY p.effective_at, p.entry_id
        """
    )
    running: dict[int, int] = defaultdict(int)
    for r in rows:
        running[r["account_id"]] -= int(r["raw"])
        assert running[r["account_id"]] >= 0, f"account {r['account_id']} at entry {r['entry_id']}"


async def check_statement_pages(conn: Conn, account_id: int, page: int) -> None:
    expected = [
        r[0]
        for r in await conn.fetch(
            "SELECT id FROM ledger.postings WHERE account_id = $1"
            " ORDER BY effective_at DESC, id DESC",
            account_id,
        )
    ]
    got: list[int] = []
    cursor = None
    for _ in range(len(expected) + 2):  # a cursor that doesn't advance must fail, not hang
        body = await queries.statement(conn, account_id, limit=page, cursor=cursor)
        got += [item["posting_id"] for item in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert got == expected


def expected_counterparties(batch: list[Row], ref: str) -> dict[str, tuple[int, int, int]]:
    seen: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for r in batch:
        if r.payer == r.payee:
            continue
        if r.payer == ref:
            c = seen[r.payee]
            c[0], c[1] = c[0] + 1, c[1] + minor(r.paid, r.pay_code)
        if r.payee == ref:
            c = seen[r.payer]
            c[0], c[2] = c[0] + 1, c[2] + minor(r.received, r.recv_code)
    return {k: (v[0], v[1], v[2]) for k, v in seen.items()}


def test_random_files_load_like_the_model(db: Db) -> None:
    loop = asyncio.new_event_loop()
    pool = run(loop, create_pool(db.writer, 1, 2))
    tmp = Path(tempfile.mkdtemp())

    async def scenario(batch: list[Row], chunk: int, page: int, pick: int) -> None:
        admin = await asyncpg.connect(db.admin)
        try:
            await admin.execute(truncate_sql())
        finally:
            await admin.close()
        exp = expect(batch)
        async with pool.acquire() as conn:
            res = await ingest(conn, write_csv(tmp / "f.csv", batch), chunk_rows=chunk)
            assert res.entries == len(batch)
            assert await find_violations(conn) == {}
            ids = await ids_by_ref(conn)
            got = {
                ref: -int(await conn.fetchval(
                    "SELECT balance FROM ledger.account_balances WHERE account_id = $1", ids[ref]
                ))
                for ref in exp.balances
            }  # fmt: skip
            assert got == exp.balances
            await check_never_negative(conn)

            ref = sorted(exp.balances)[pick % len(exp.balances)]
            await check_statement_pages(conn, ids[ref], page)
            body = await queries.counterparties(conn, ids[ref], limit=100)
            names = {v: k for k, v in ids.items()}
            assert {
                names[c["account_id"]]: (c["entries"], c["debits"], c["credits"])
                for c in body["counterparties"]
            } == expected_counterparties(batch, ref)
            days = (await queries.activity(conn, ids[ref]))["days"]
            assert sum(d["net"] for d in days) == exp.balances[ref]
            assert [d["day"] for d in days] == sorted({d["day"] for d in days})

    @settings(max_examples=max(10, settings().max_examples // 4))
    @given(
        batch=st.lists(rows(), min_size=1, max_size=25),
        chunk=st.integers(1, 10),
        page=st.integers(1, 4),
        pick=st.integers(0, 100),
    )
    def check(batch: list[Row], chunk: int, page: int, pick: int) -> None:
        run(loop, scenario(batch, chunk, page, pick))

    try:
        check()
    finally:
        run(loop, pool.close())
        loop.close()


def test_model_orders_ties_by_file_row() -> None:
    a = Row(T0, "1", "A", "1", "B", Decimal(1), "US Dollar", Decimal(1), "US Dollar")
    b = Row(T0, "1", "B", "1", "A", Decimal(1), "US Dollar", Decimal(1), "US Dollar")
    assert in_ledger_order([a, b]) == [a, b]
