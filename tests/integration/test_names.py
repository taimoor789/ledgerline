"""Account numbers become made-up names for people, and names become numbers for the agent."""

import json

import asyncpg
import httpx
import pytest

from ledgerline.api.app import Agent, create_app
from ledgerline.bank import names
from ledgerline.config import Settings
from ledgerline.ledger import service
from ledgerline.money import AccountType
from tests.integration.test_agent import Scripted, sql

pytestmark = pytest.mark.db


async def _account(pool: asyncpg.Pool, admin: asyncpg.Pool, number: str, name: str) -> int:
    async with pool.acquire() as conn, conn.transaction():
        made = await service.create_account(
            conn,
            external_ref=f"0123:{number}:USD",
            account_type=AccountType.LIABILITY,
            currency="USD",
            allow_negative=False,
        )
    await admin.execute("INSERT INTO bank.holders VALUES ($1, $2)", number, name)
    return int(made["id"])


async def test_questions_and_answers(
    pool: asyncpg.Pool, admin: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None
) -> None:
    # Ids only stand for accounts when they aren't part of an amount.
    await admin.execute("ALTER TABLE ledger.accounts ALTER COLUMN id RESTART WITH 5000")
    account = await _account(pool, admin, "80AB12CD0", "Corvane Trading")
    llm = Scripted(
        sql("SELECT account_id, account_number, 7 AS payments FROM accounts"),
        f"Account {account} (80AB12CD0) made 7 payments of {account}.00 USD.",
    )
    app = create_app(
        Settings(database_url="unused", public_demo=True), pool, Agent(llm, agent_pool)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/agent/ask", json={"question": "How often does corvane trading pay?"})
    assert "account number 80AB12CD0 pay?" in llm.seen[0].user
    assert all("Corvane" not in request.user for request in llm.seen)
    assert r.json()["rows"] == [["Corvane Trading", "Corvane Trading", 7]]
    assert r.json()["answer"] == (
        f"Corvane Trading (Corvane Trading) made 7 payments of {account}.00 USD."
    )
    kept = await pool.fetchval("SELECT body FROM ledger.saved_answers")
    assert "80AB12CD0" not in json.dumps({k: kept[k] for k in ("answer", "rows")})


async def test_unknown_names_stay_as_they_are(
    pool: asyncpg.Pool, admin: asyncpg.Pool, clean: None
) -> None:
    await _account(pool, admin, "80AB12CD0", "Corvane Trading")
    for text in ("Who is Corvane, Trading?", "Largest payment in EUR?", ""):
        assert await names.to_numbers(pool, text) == text
    asked = "Did account Corvane Trading pay CORVANE  TRADING?"
    assert await names.to_numbers(pool, asked) == (
        "Did account number 80AB12CD0 pay account number 80AB12CD0?"
    )


async def test_statements_name_both_sides(
    pool: asyncpg.Pool, admin: asyncpg.Pool, clean: None
) -> None:
    me = await _account(pool, admin, "80AB12CD0", "Corvane Trading")
    other = await _account(pool, admin, "80AB12CD1", "Halwick Foods")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("UPDATE ledger.account_balances SET balance = 0")
        source = await service.create_account(
            conn, external_ref="fund", account_type=AccountType.EQUITY, currency="USD",
            allow_negative=True,
        )  # fmt: skip
        moved = [
            await service.transfer(
                conn, from_account_id=a, to_account_id=b, amount=50, currency="USD", memo=None,
                effective_at=None,
            )
            for a, b in ((source["id"], other), (other, me))
        ]  # fmt: skip
    line = {"description": None}
    got = await names.in_statement(
        pool,
        {
            "account_id": me,
            "results": [
                {**line, "entry_id": moved[1]["entry_id"]},
                {"description": "WIRE OUT A/C 0123-80AB12CD1", "entry_id": None},
                {"description": "WIRE OUT A/C 0123-9FFFFFFF0", "entry_id": None},
                {**line, "entry_id": None},
            ],
        },
    )
    assert got["holder"] == "Corvane Trading"
    assert [r["party"] for r in got["results"]] == ["Halwick Foods", "Halwick Foods", None, None]
