"""Random batches of concurrent transfers, under each strategy, keep every invariant.

The final ledger must equal the start plus exactly the transfers that returned 201.
"""

import asyncio
import uuid
from collections.abc import Coroutine
from typing import Any

import asyncpg
import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ledgerline.api.app import create_app
from ledgerline.db import create_pool
from ledgerline.ledger.concurrency import Strategy
from ledgerline.ledger.consistency import find_violations
from tests.conftest import Db, app_settings, truncate_sql

pytestmark = pytest.mark.db

N_ACCOUNTS = 5

batches = st.lists(
    st.tuples(
        st.integers(0, N_ACCOUNTS - 1), st.integers(0, N_ACCOUNTS - 1), st.integers(1, 400)
    ).filter(lambda t: t[0] != t[1]),
    min_size=5,
    max_size=40,
)
start_balances = st.lists(st.integers(0, 1_000), min_size=N_ACCOUNTS, max_size=N_ACCOUNTS)


def run[T](loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, T]) -> T:
    return loop.run_until_complete(coro)


@pytest.mark.parametrize("strategy", list(Strategy), ids=[s.value for s in Strategy])
def test_concurrent_batches_keep_invariants(db: Db, strategy: Strategy) -> None:
    loop = asyncio.new_event_loop()
    pool = run(loop, create_pool(db.writer, 1, 45))
    app = create_app(app_settings(strategy), pool=pool)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def post(path: str, body: dict[str, Any]) -> httpx.Response:
        return await client.post(path, json=body, headers={"Idempotency-Key": uuid.uuid4().hex})

    async def scenario(start: list[int], batch: list[tuple[int, int, int]]) -> None:
        admin = await asyncpg.connect(db.admin)
        try:
            await admin.execute(truncate_sql())
        finally:
            await admin.close()

        world = (
            await post(
                "/accounts",
                {"external_ref": "w", "type": "equity", "currency": "USD", "allow_negative": True},
            )
        ).json()["id"]
        ids = []
        for i, amount in enumerate(start):
            r = await post(
                "/accounts", {"external_ref": f"a{i}", "type": "liability", "currency": "USD"}
            )
            ids.append(r.json()["id"])
            if amount:
                body = {"from_account_id": world, "to_account_id": ids[-1], "amount": amount}
                await post("/transfers", body | {"currency": "USD"})

        results = await asyncio.gather(
            *(
                post(
                    "/transfers",
                    {
                        "from_account_id": ids[s],
                        "to_account_id": ids[d],
                        "amount": amt,
                        "currency": "USD",
                    },
                )
                for s, d, amt in batch
            )
        )

        expected = list(start)
        for (s, d, amt), r in zip(batch, results, strict=True):
            assert r.status_code in (201, 409), r.text
            if r.status_code == 201:
                expected[s] -= amt
                expected[d] += amt

        async with pool.acquire() as conn:
            assert await find_violations(conn) == {}
            actual = [
                -int(
                    await conn.fetchval(
                        "SELECT balance FROM ledger.account_balances WHERE account_id = $1", i
                    )
                )
                for i in ids
            ]
        assert actual == expected
        assert all(b >= 0 for b in actual)

    @settings(max_examples=max(10, settings().max_examples // 4))
    @given(start=start_balances, batch=batches)
    def check(start: list[int], batch: list[tuple[int, int, int]]) -> None:
        run(loop, scenario(start, batch))

    try:
        check()
    finally:
        run(loop, client.aclose())
        run(loop, pool.close())
        loop.close()
