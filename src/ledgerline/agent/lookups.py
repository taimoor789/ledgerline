"""The only things an investigation can do: fixed, parameterised, read-only lookups."""

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import asyncpg

from ledgerline.agent.guard import SCHEMA
from ledgerline.telemetry import step

type Direction = Literal["out", "in"]
Row = asyncpg.Record


class TooSlow(Exception):
    """A lookup hit its time limit."""


@dataclass(frozen=True)
class Scope:
    """What one investigation may look at. The LLM can't change any of it."""

    start: datetime
    until: datetime
    depth: int = 3
    window: timedelta = timedelta(days=3)
    min_amount: int = 0
    fanout: int = 25
    first: int = 200
    timeout_ms: int = 10_000


@dataclass(frozen=True)
class Lookup:
    id: str  # Q1, Q2, ...: what the report cites
    tool: str
    args: dict[str, Any]
    data: dict[str, Any]
    row_count: int
    ms: int


@dataclass
class Facts:
    """Everything the rules and the LLM know about one connected account."""

    account_id: int
    name: str
    currency: str
    payers: int
    payees: int
    payments_in: int
    payments_out: int
    received_minor: int
    sent_minor: int
    passed_on: int
    hops_out: int | None = None  # money from the start account reached it in this many hops
    hops_in: int | None = None  # its money reached the start account in this many hops
    paid_to_start: int = 0
    paid_by_start: int = 0
    # The start account's direct counterparties that also deal with this account.
    shared: tuple[int, ...] = ()

    @property
    def round_trip(self) -> bool:
        return self.hops_out is not None and self.hops_in is not None

    @property
    def direct(self) -> bool:
        return self.paid_to_start + self.paid_by_start > 0

    @property
    def distance(self) -> int:
        if self.direct:
            return 1
        near = [h for h in (self.hops_out, self.hops_in) if h is not None]
        return min([*near, 2] if self.shared else [*near, 99])


# passed_on: incoming payments followed within two days by an outgoing one of 80-100% of the
# amount. Skipped for very busy accounts, where matches happen by chance.
_FACTS = """
WITH o AS (
  SELECT from_account_id AS id, count(*) AS n, count(DISTINCT to_account_id) AS others,
         sum(sent_minor)::bigint AS total
  FROM payments
  WHERE from_account_id = ANY($1::bigint[]) AND to_account_id <> from_account_id
    AND occurred_at >= $2 AND occurred_at < $3
  GROUP BY 1
), i AS (
  SELECT to_account_id AS id, count(*) AS n, count(DISTINCT from_account_id) AS others,
         sum(received_minor)::bigint AS total
  FROM payments
  WHERE to_account_id = ANY($1::bigint[]) AND to_account_id <> from_account_id
    AND occurred_at >= $2 AND occurred_at < $3
  GROUP BY 1
)
SELECT a.account_id, a.bank, a.account_number, a.currency,
       coalesce(i.others, 0) AS payers, coalesce(o.others, 0) AS payees,
       coalesce(i.n, 0) AS payments_in, coalesce(o.n, 0) AS payments_out,
       coalesce(i.total, 0) AS received_minor, coalesce(o.total, 0) AS sent_minor,
       CASE WHEN o.n <= 500 THEN (
         SELECT count(*) FROM payments p
         WHERE p.to_account_id = a.account_id AND p.from_account_id <> a.account_id
           AND p.occurred_at >= $2 AND p.occurred_at < $3
           AND EXISTS (
             SELECT 1 FROM payments q
             WHERE q.from_account_id = a.account_id AND q.to_account_id <> a.account_id
               AND q.occurred_at > p.occurred_at AND q.occurred_at < $3
               AND q.occurred_at <= p.occurred_at + interval '2 days'
               AND q.sent_minor <= p.received_minor
               AND q.sent_minor::numeric * 10 >= p.received_minor::numeric * 8)
       ) ELSE 0 END AS passed_on
FROM accounts a
LEFT JOIN o ON o.id = a.account_id
LEFT JOIN i ON i.id = a.account_id
WHERE a.account_id = ANY($1::bigint[])
ORDER BY a.account_id
"""

# Who else deals with the start account's direct counterparties. Tracing can't find these: if ten
# people pay one collector, following one payer's money never reaches the other nine.
_NEIGHBOURS = """
WITH near AS (
  SELECT DISTINCT id FROM (
    (SELECT to_account_id AS id FROM payments
     WHERE from_account_id = $1 AND to_account_id <> $1 AND occurred_at >= $2 AND occurred_at < $3
     ORDER BY occurred_at LIMIT 500)
    UNION ALL
    (SELECT from_account_id FROM payments
     WHERE to_account_id = $1 AND from_account_id <> $1 AND occurred_at >= $2 AND occurred_at < $3
     ORDER BY occurred_at LIMIT 500)) d
)
SELECT near.id AS via, o.id AS account_id
FROM near CROSS JOIN LATERAL (
  SELECT x.id, count(*) OVER () AS fan FROM (
    SELECT DISTINCT id FROM (
      (SELECT to_account_id AS id FROM payments
       WHERE from_account_id = near.id AND occurred_at >= $2 AND occurred_at < $3
       ORDER BY occurred_at LIMIT 1000)
      UNION ALL
      (SELECT from_account_id FROM payments
       WHERE to_account_id = near.id AND occurred_at >= $2 AND occurred_at < $3
       ORDER BY occurred_at LIMIT 1000)) e
    WHERE id <> near.id) x) o
WHERE o.fan <= $4 AND o.id <> $1
ORDER BY 1, 2
"""

_PAYMENTS = """
SELECT p.entry_id, p.occurred_at, p.from_account_id, p.to_account_id, p.sent_minor,
       p.sent_currency, p.payment_format, e.memo
FROM payments p JOIN entries e ON e.entry_id = p.entry_id
WHERE {side} = $1 AND ($2::bigint IS NULL OR {other} = $2)
  AND p.from_account_id <> p.to_account_id AND p.occurred_at >= $3 AND p.occurred_at < $4
ORDER BY p.sent_minor DESC, p.entry_id LIMIT 10
"""

_MEMOS = """
SELECT p.entry_id, p.occurred_at, p.from_account_id, p.to_account_id, p.sent_minor,
       p.sent_currency, p.payment_format, e.memo
FROM entries e JOIN payments p ON p.entry_id = e.entry_id
WHERE e.entry_id = ANY($1::bigint[]) AND e.memo IS NOT NULL
  AND p.from_account_id = ANY($2::bigint[])
ORDER BY p.entry_id LIMIT 20
"""


def written(minor: int, currency: str, places: int) -> str:
    """Written out in full, so the LLM never has to move a decimal point."""
    sign, digits = "-" if minor < 0 else "", str(abs(minor)).rjust(places + 1, "0")
    whole = digits[:-places] + "." + digits[-places:] if places else digits
    return f"{sign}{whole} {currency}"


@dataclass
class Book:
    """Runs lookups and keeps every result, numbered, so findings can cite them."""

    pool: asyncpg.Pool
    scope: Scope
    lookups: list[Lookup] = field(default_factory=list)
    exponents: dict[str, int] = field(default_factory=dict)

    async def fetch(self, sql: str, *args: Any) -> list[Row]:
        async with self.pool.acquire() as conn, conn.transaction(readonly=True):
            await conn.execute(
                f"SET LOCAL search_path = {SCHEMA};"
                f"SET LOCAL statement_timeout = {int(self.scope.timeout_ms)};"
                "SET LOCAL timezone = 'UTC'; SET LOCAL plan_cache_mode = force_custom_plan"
            )
            try:
                rows: list[Row] = await conn.fetch(sql, *args)
            except asyncpg.QueryCanceledError as e:
                raise TooSlow("that lookup took too long") from e
            return rows

    def add(
        self, tool: str, args: dict[str, Any], data: dict[str, Any], rows: int, began: float
    ) -> Lookup:
        ms = round((time.perf_counter() - began) * 1000)
        done = Lookup(f"Q{len(self.lookups) + 1}", tool, args, data, rows, ms)
        self.lookups.append(done)
        return done

    def money(self, minor: int, currency: str) -> str:
        return written(minor, currency, self.exponents.get(currency, 0))

    async def load_currencies(self) -> None:
        rows = await self.fetch("SELECT code, exponent FROM currencies")
        self.exponents = {r["code"]: r["exponent"] for r in rows}

    @step("lookup.facts")
    async def facts(self, account_ids: Iterable[int]) -> dict[int, Facts]:
        rows = await self.fetch(_FACTS, list(account_ids), self.scope.start, self.scope.until)
        out = {}
        for r in rows:
            row = dict(r)
            bank, number = row.pop("bank"), row.pop("account_number")
            name = f"{bank}:{number}" if bank else number
            out[row["account_id"]] = Facts(name=name[:80], **row)
        return out

    @step("lookup.trace")
    async def trace(self, account_id: int, direction: Direction) -> list[Row]:
        s = self.scope
        return await self.fetch(
            "SELECT * FROM trace_funds($1, $2, $3, $4, $5, $6, $7, $8, $9)",
            account_id, direction, s.depth, s.window, s.min_amount, s.start, s.until, s.fanout,
            s.first,
        )  # fmt: skip

    @step("lookup.neighbours")
    async def neighbours(self, account_id: int) -> list[Row]:
        s = self.scope
        return await self.fetch(_NEIGHBOURS, account_id, s.start, s.until, s.fanout)

    @step("lookup.memos")
    async def memos(self, edges: list[Row]) -> list[Row]:
        """The traced payments that carry a memo."""
        entries = sorted({e["entry_id"] for e in edges})
        return await self.fetch(_MEMOS, entries, sorted({e["from_account_id"] for e in edges}))

    @step("lookup.payments")
    async def payments(self, account_id: int, other: int | None) -> list[Row]:
        """The largest payments each way, with memos."""
        rows: list[Row] = []
        for side, o in (
            ("p.from_account_id", "p.to_account_id"),
            ("p.to_account_id", "p.from_account_id"),
        ):
            sql = _PAYMENTS.format(side=side, other=o)
            rows += await self.fetch(sql, account_id, other, self.scope.start, self.scope.until)
        return rows
