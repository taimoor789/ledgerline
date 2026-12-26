"""The MCP tools read through the same guard and role as the agent."""

from typing import Any

import asyncpg
import httpx
import pytest
from mcp import Client

from ledgerline.mcp_server import create_server
from tests.integration.helpers import account, post, transfer

pytestmark = pytest.mark.db


@pytest.fixture
async def ids(client: httpx.AsyncClient, admin: asyncpg.Pool) -> dict[str, int]:
    world = await account(client, "world", type="equity", allow_negative=True)
    a, b, c = [await account(client, f"0{n}:ACC{n}") for n in (1, 2, 3)]
    legs = [
        {"account_id": world, "direction": "debit", "amount": 9000},
        {"account_id": a, "direction": "credit", "amount": 9000},
    ]
    assert (await post(client, "/entries", {"currency": "USD", "legs": legs})).status_code == 201
    assert (await transfer(client, a, b, 5000)).status_code == 201
    assert (await transfer(client, b, c, 4900)).status_code == 201
    await admin.execute("SELECT agent.refresh_payments()")
    return {"a": a, "b": b, "c": c}


async def _call(agent_pool: asyncpg.Pool, tool: str, **args: Any) -> Any:
    async with Client(create_server(agent_pool)) as c:
        return await c.call_tool(tool, args)


def _text(result: Any) -> str:
    return "\n".join(c.text for c in result.content)


async def test_every_tool_is_marked_read_only(agent_pool: asyncpg.Pool) -> None:
    async with Client(create_server(agent_pool)) as c:
        tools = (await c.list_tools()).tools
    assert {t.name for t in tools} == {
        "describe_views", "query_ledger", "account_summary", "trace_money", "largest_payments",
    }  # fmt: skip
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)
    assert all(t.description for t in tools)


async def test_query(agent_pool: asyncpg.Pool, ids: dict[str, int]) -> None:
    assert "payments" in _text(await _call(agent_pool, "describe_views"))
    r = await _call(
        agent_pool, "query_ledger", sql="SELECT sent_minor FROM payments ORDER BY sent_minor"
    )
    assert not r.is_error
    assert [4900] in r.structured_content["rows"]
    assert r.structured_content["truncated"] is False


@pytest.mark.parametrize(
    ("sql", "why"),
    [
        ("DELETE FROM payments", "only SELECT"),
        ("SELECT * FROM ledger.audit_log", "not allowed"),
        ("SELECT pg_sleep(5)", "not allowed"),
        ("SELECT nope FROM payments", "nope"),
    ],
)
async def test_bad_queries_come_back_as_errors(
    agent_pool: asyncpg.Pool, sql: str, why: str
) -> None:
    r = await _call(agent_pool, "query_ledger", sql=sql)
    assert r.is_error
    assert why in _text(r)


async def test_lookups(agent_pool: asyncpg.Pool, ids: dict[str, int]) -> None:
    r = await _call(agent_pool, "account_summary", account_id=ids["b"])
    assert not r.is_error, _text(r)
    assert r.structured_content["received_minor"] == 5000
    assert r.structured_content["sent_minor"] == 4900
    traced = await _call(agent_pool, "trace_money", account_id=ids["a"], direction="out")
    assert not traced.is_error, _text(traced)
    assert "4900" in _text(traced)
    largest = await _call(agent_pool, "largest_payments", account_id=ids["b"])
    assert not largest.is_error, _text(largest)
    assert "5000" in _text(largest)


async def test_unknown_account_and_bad_arguments(agent_pool: asyncpg.Pool) -> None:
    assert "not found" in _text(await _call(agent_pool, "account_summary", account_id=999_999))
    assert (await _call(agent_pool, "account_summary", account_id=1, days=365)).is_error
