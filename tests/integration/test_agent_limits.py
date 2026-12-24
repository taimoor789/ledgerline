"""Spending and rate limits, against real Postgres."""

import asyncio

import asyncpg
import httpx
import pytest

from ledgerline.agent.budget import BudgetExceeded, DbBudget
from ledgerline.agent.llm import OutOfUsage
from ledgerline.agent.ratelimit import Rates, count_question
from ledgerline.api.app import Agent, create_app
from ledgerline.api.routes.agent import OUT_OF_USAGE
from ledgerline.config import Settings
from ledgerline.ledger.errors import RequestError
from tests.conftest import Db
from tests.integration.test_agent import Scripted

pytestmark = pytest.mark.db


async def spent(pool: asyncpg.Pool) -> int:
    n: int = await pool.fetchval("SELECT coalesce(sum(micro_usd), 0)::bigint FROM ledger.llm_spend")
    return n


async def test_parallel_calls_cannot_overspend(pool: asyncpg.Pool, clean: None) -> None:
    budget = DbBudget(pool, daily=1_000, total=10_000)
    got = await asyncio.gather(*(budget.reserve(100) for _ in range(40)), return_exceptions=True)
    assert sum(isinstance(g, BudgetExceeded) for g in got) == 30
    assert await spent(pool) == 1_000


async def test_total_counts_earlier_days(pool: asyncpg.Pool, clean: None) -> None:
    await pool.execute("INSERT INTO ledger.llm_spend VALUES ('2020-01-01', 950)")
    budget = DbBudget(pool, daily=1_000, total=1_000)
    with pytest.raises(BudgetExceeded, match="total"):
        await budget.reserve(51)
    day = await budget.reserve(50)
    await budget.refund(day, 30)
    assert await spent(pool) == 970


async def test_daily_limit_resets(pool: asyncpg.Pool, clean: None) -> None:
    await pool.execute("INSERT INTO ledger.llm_spend VALUES ('2020-01-01', 950)")
    budget = DbBudget(pool, daily=100, total=10_000)
    await budget.reserve(100)
    with pytest.raises(BudgetExceeded, match="daily"):
        await budget.reserve(1)


async def test_question_limits(
    pool: asyncpg.Pool, admin: asyncpg.Pool, clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The day window, so the clock can't roll over mid-test.
    rates = Rates(visitor_per_minute=100, visitor_per_day=3, all_per_minute=100)
    got = await asyncio.gather(
        *(count_question(pool, "a", rates) for _ in range(10)), return_exceptions=True
    )
    refused = [g for g in got if isinstance(g, RequestError)]
    assert len(refused) == 7
    assert refused[0].status == 429
    assert int(refused[0].headers["Retry-After"]) >= 1
    await count_question(pool, "b", rates)

    await admin.execute("UPDATE ledger.question_counts SET window_start = '2020-01-01'")
    await count_question(pool, "a", rates)
    old = "SELECT count(*) FROM ledger.question_counts WHERE window_start < '2021-01-01'"
    assert await pool.fetchval(old) == 0


@pytest.mark.parametrize(
    "rates", [Rates(visitor_per_minute=0), Rates(visitor_per_day=0), Rates(all_per_minute=0)]
)
async def test_over_limit_never_reaches_the_llm(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None, rates: Rates
) -> None:
    llm = Scripted()
    app = create_app(pool=pool, agent_tools=Agent(llm, agent_pool, rates=rates))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/agent/ask", json={"question": "hi"})
    assert (r.status_code, r.json()["error"]["code"]) == (429, "rate_limited")
    assert llm.seen == []


@pytest.mark.parametrize("key", ["", "not-a-real-key"])
async def test_agent_is_on_only_with_a_key(db: Db, clean: None, key: str) -> None:
    settings = Settings(
        database_url=db.writer,
        agent_database_url=db.agent,
        anthropic_api_key=key,
        llm_total_budget_micro_usd=0,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as c,
    ):
        r = await c.post("/agent/ask", json={"question": "hi"})
    if key:
        assert (r.status_code, r.json()["error"]) == (
            503,
            {"code": "llm_out_of_usage", "message": OUT_OF_USAGE},
        )
    else:
        assert r.status_code == 503


async def test_running_out_midway_keeps_the_rows(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None
) -> None:
    llm = Scripted('{"sql": "SELECT 1 AS x"}', OutOfUsage("no credit"))
    app = create_app(pool=pool, agent_tools=Agent(llm, agent_pool))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/agent/ask", json={"question": "hi"})
    body = r.json()
    assert (r.status_code, body["rows"], body["answer"]) == (200, [[1]], None)
    assert body["error"] == OUT_OF_USAGE
    assert await pool.fetchval("SELECT error FROM ledger.agent_runs") == "no credit"
