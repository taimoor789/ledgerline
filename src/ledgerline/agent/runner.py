"""Runs checked SQL as the read-only role, inside hard limits."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import asyncpg

from ledgerline import telemetry
from ledgerline.agent.guard import SCHEMA, Checked, GuardError, check, check_account_ids


@dataclass(frozen=True)
class Limits:
    max_rows: int = 200
    timeout_ms: int = 30_000
    work_mem_mb: int = 64
    max_cost: float = 5_000_000


@dataclass(frozen=True)
class Rows:
    sql: str
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool


class QueryError(Exception):
    """The query was refused or failed. The message is safe to send back to the LLM."""


async def run(pool: asyncpg.Pool, sql: str, limits: Limits, question: str = "") -> Rows:
    """Raises GuardError or QueryError."""
    with telemetry.tracer.start_as_current_span("agent.query") as span:
        try:
            checked = check(sql, limits.max_rows)
            check_account_ids(checked.sql, question)
        except GuardError:
            span.set_attribute("ledgerline.guard", "blocked")
            raise
        span.set_attribute("ledgerline.guard", "passed")
        rows = await _run(pool, checked, limits)
        span.set_attribute("ledgerline.rows", len(rows.rows))
        return rows


async def _run(pool: asyncpg.Pool, checked: Checked, limits: Limits) -> Rows:
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(
            f"SET LOCAL search_path = {SCHEMA};"
            f"SET LOCAL statement_timeout = {int(limits.timeout_ms)};"
            f"SET LOCAL work_mem = '{int(limits.work_mem_mb)}MB';"
            "SET LOCAL timezone = 'UTC'"
        )
        try:
            plan = await conn.fetchval("EXPLAIN (FORMAT JSON) " + checked.sql)
            cost = plan[0]["Plan"]["Total Cost"]
            if cost > limits.max_cost:
                raise QueryError("query is too expensive; filter or aggregate more")
            stmt = await conn.prepare(checked.sql)
            found = await stmt.fetch()
        except asyncpg.QueryCanceledError as e:
            raise QueryError("query took too long") from e
        except (asyncpg.PostgresError, asyncpg.InterfaceError) as e:
            raise QueryError(str(e)) from e
        columns = [a.name for a in stmt.get_attributes()]
    rows = [tuple(r.values()) for r in found[: limits.max_rows]]
    return Rows(checked.sql, columns, rows, len(found) > limits.max_rows)


def to_json(value: Any) -> Any:
    """Integers stay integers; fractions become strings, never floats."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [to_json(v) for v in value]
    return str(value)
