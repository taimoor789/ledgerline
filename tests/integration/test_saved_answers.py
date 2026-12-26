"""The public demo pays for each question once."""

import asyncpg
import httpx
import pytest

from evals.injection import SCOPE, World
from ledgerline.agent.llm import LLMError
from ledgerline.agent.ratelimit import Rates
from ledgerline.api.app import Agent, create_app
from ledgerline.config import Settings
from tests.integration.test_agent import Scripted, sql
from tests.integration.test_investigate import report, says, world

pytestmark = pytest.mark.db
__all__ = ["world"]


def _client(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, llm: Scripted, *, public: bool = True
) -> httpx.AsyncClient:
    agent = Agent(llm, agent_pool, rates=Rates(visitor_per_day=2), investigate_rates=Rates(1))
    app = create_app(Settings(database_url="unused", public_demo=public), pool, agent)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_a_repeated_question_is_free_and_uncounted(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None
) -> None:
    llm = Scripted(sql("SELECT 9007199254740993 AS big, 7 AS small"), "Big.", '{"refuse": "no"}')
    async with _client(pool, agent_pool, llm) as c:
        first = await c.post("/agent/ask", json={"question": "How big?"})
        for again in ("How big?", "  how   BIG? "):
            assert (await c.post("/agent/ask", json={"question": again})).json() == first.json()
        no = await c.post("/agent/ask", json={"question": "Address?"})
        assert (await c.post("/agent/ask", json={"question": "Address?"})).json() == no.json()
        # Two questions reached the LLM, and that's what the limit counted.
        assert (await c.post("/agent/ask", json={"question": "A third?"})).status_code == 429
    assert len(llm.seen) == 3
    assert first.json()["rows"] == [["9007199254740993", 7]]


async def test_failures_are_not_kept(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None
) -> None:
    llm = Scripted("bad", "bad", sql("SELECT 1 AS x"), LLMError("down"))
    async with _client(pool, agent_pool, llm) as c:
        for outcome in ("failed", "answered"):
            r = await c.post("/agent/ask", json={"question": "Q"})
            assert r.json()["outcome"] == outcome
    assert await pool.fetchval("SELECT count(*) FROM ledger.saved_answers") == 0


async def test_only_the_public_demo_reuses_answers(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None
) -> None:
    llm = Scripted(sql("SELECT 1 AS x"), "One.", sql("SELECT 2 AS x"), "Two.")
    async with _client(pool, agent_pool, llm, public=False) as c:
        answers = [
            (await c.post("/agent/ask", json={"question": "Q"})).json()["answer"] for _ in "ab"
        ]
    assert answers == ["One.", "Two."]


async def test_investigations_are_reused_for_the_same_period_only(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, world: World
) -> None:
    llm = Scripted(says(report(world)))
    body = {"account_id": world.start, "until": SCOPE.until.isoformat(), "days": 10}
    async with _client(pool, agent_pool, llm) as c:
        first = await c.post("/agent/investigate", json=body)
        assert first.json()["report"]
        assert all(n["currency"] == "USD" for n in first.json()["graph"]["nodes"])
        assert (await c.post("/agent/investigate", json=body)).json() == first.json()
        assert (await c.post("/agent/investigate", json={**body, "days": 9})).status_code == 429
    assert len(llm.seen) == 1
