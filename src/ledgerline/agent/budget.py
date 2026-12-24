"""Spending limits. The most a call can cost is set aside before it's sent."""

from collections.abc import Callable
from datetime import date
from typing import Protocol

import asyncpg

from ledgerline.agent.llm import LLM, Completion, LLMError, OutOfUsage, Request

_LOCK = 7_301_001


class BudgetExceeded(OutOfUsage):
    def __init__(self, which: str) -> None:
        super().__init__(f"the {which} LLM budget is used up", cost_micro_usd=0)


class Budget(Protocol):
    async def reserve(self, micro_usd: int) -> date | None: ...

    async def refund(self, day: date | None, micro_usd: int) -> None: ...


class RunBudget:
    """In memory, for one eval run."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.spent = 0

    async def reserve(self, micro_usd: int) -> None:
        if self.spent + micro_usd > self.limit:
            raise BudgetExceeded("run")
        self.spent += micro_usd

    async def refund(self, day: date | None, micro_usd: int) -> None:
        self.spent -= micro_usd


class DbBudget:
    """Shared by every API process and kept across restarts."""

    def __init__(self, pool: asyncpg.Pool, daily: int, total: int) -> None:
        self._pool = pool
        self._daily = daily
        self._total = total

    async def reserve(self, micro_usd: int) -> date:
        async with self._pool.acquire() as conn, conn.transaction():
            # One at a time, or two calls could both take the last of the budget.
            await conn.execute("SELECT pg_advisory_xact_lock($1)", _LOCK)
            row = await conn.fetchrow(
                """
                SELECT t.today,
                       coalesce(sum(s.micro_usd), 0)::bigint AS total,
                       coalesce(sum(s.micro_usd) FILTER (WHERE s.day = t.today), 0)::bigint AS day
                FROM (SELECT (now() AT TIME ZONE 'UTC')::date AS today) t
                LEFT JOIN ledger.llm_spend s ON true
                GROUP BY t.today
                """
            )
            assert row is not None
            if row["total"] + micro_usd > self._total:
                raise BudgetExceeded("total")
            if row["day"] + micro_usd > self._daily:
                raise BudgetExceeded("daily")
            await conn.execute(
                """
                INSERT INTO ledger.llm_spend AS s (day, micro_usd) VALUES ($1, $2)
                ON CONFLICT (day) DO UPDATE SET micro_usd = s.micro_usd + excluded.micro_usd
                """,
                row["today"],
                micro_usd,
            )
            today: date = row["today"]
            return today

    async def refund(self, day: date | None, micro_usd: int) -> None:
        await self._pool.execute(
            "UPDATE ledger.llm_spend SET micro_usd = micro_usd - $2 WHERE day = $1", day, micro_usd
        )


class BudgetedLLM:
    """Refuses a call the budget can't cover. If the real cost is unknown, assumes the most."""

    def __init__(self, inner: LLM, budget: Budget, max_cost: Callable[[Request], int]) -> None:
        self.model = inner.model
        self._inner = inner
        self._budget = budget
        self._max_cost = max_cost

    async def complete(self, request: Request) -> Completion:
        reserved = self._max_cost(request)
        day = await self._budget.reserve(reserved)
        cost: int | None = None
        try:
            completion = await self._inner.complete(request)
            cost = completion.cost_micro_usd
            return completion
        except LLMError as e:
            cost = e.cost_micro_usd
            raise
        finally:
            if cost is not None:
                await self._budget.refund(day, reserved - cost)
