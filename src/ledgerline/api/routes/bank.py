"""The demo bank: a visitor's practice customers, payments and staff decisions."""

import time
from typing import Annotated, Any, Literal

import asyncpg
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ledgerline.agent.ratelimit import Rates, count_question, visitor
from ledgerline.api.access import visitor_ip
from ledgerline.api.deps import idempotent_write, strategy
from ledgerline.api.schemas import Id
from ledgerline.bank import practice
from ledgerline.db import Conn
from ledgerline.ledger.errors import RequestError
from ledgerline.money import Amount

router = APIRouter(prefix="/bank", tags=["demo bank"])

NEW_BANKS = Rates(visitor_per_minute=5, visitor_per_day=20, all_per_minute=30)
CHANGES = Rates(visitor_per_minute=30, visitor_per_day=300, all_per_minute=300)
SIZE_CHECK_S = 60

BigId = Annotated[Id, Field(lt=2**63)]
UrlId = Annotated[int, Field(ge=1, lt=2**63)]  # text in a URL, so not strict
Token = Annotated[str | None, Header(alias="X-Visitor", max_length=100)]
Key = Annotated[str | None, Header(alias="Idempotency-Key")]


def _text(longest: int) -> Any:
    return StringConstraints(
        strip_whitespace=True, min_length=1, max_length=longest, strict=True,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    )  # fmt: skip


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewCustomer(_Body):
    name: Annotated[str, _text(40)]
    kind: Literal["personal", "business"]


class Payment(_Body):
    from_account_id: BigId
    to_account_id: BigId
    amount: Amount  # cents
    note: Annotated[str, _text(60)] | None = None


class Nothing(_Body):
    pass


class Decided(_Body):
    account_id: BigId
    decision: Literal["new", "escalated", "fine"]


class Reviewed(_Body):
    decision: Literal["approve", "block"]


def _pool(request: Request) -> asyncpg.Pool:
    pool: asyncpg.Pool | None = getattr(request.app.state, "practice", None)
    if pool is None:
        raise RequestError(503, "bank_unavailable", "the demo bank isn't set up")
    return pool


async def _changing(request: Request, token: str | None) -> tuple[asyncpg.Pool, int]:
    """The visitor, once we know they may write and there's space to."""
    pool = _pool(request)
    who = await practice.find_visitor(pool, token)
    await count_question(pool, f"id:{who}", CHANGES, kind="change:")
    await _check_space(request, pool)
    return pool, who


async def _check_space(request: Request, pool: asyncpg.Pool) -> None:
    # Ledger rows are never deleted, so the whole demo stops growing at a fixed size.
    state = request.app.state
    if time.monotonic() - state.practice_checked > SIZE_CHECK_S:
        size = await pool.fetchval("SELECT pg_database_size(current_database())")
        state.practice_full = size >= state.practice_max_mb * 1024 * 1024
        state.practice_checked = time.monotonic()
    if state.practice_full:
        raise RequestError(503, "bank_full", "This demo is full, so it can't save new changes.")


async def _write(
    request: Request, token: str | None, key: str | None, body: BaseModel, work: Any
) -> JSONResponse:
    pool, who = await _changing(request, token)

    async def run(conn: Conn) -> dict[str, Any]:
        done: dict[str, Any] = await work(conn, who)
        return done

    return await idempotent_write(request, key, body, run, on=pool, client_id=f"visitor:{who}")


@router.post("/visitors", status_code=201)
async def open_bank(request: Request) -> dict[str, Any]:
    pool = _pool(request)
    address = visitor(visitor_ip(request))
    await count_question(pool, address, NEW_BANKS, kind="bank:")
    await _check_space(request, pool)
    async with pool.acquire() as conn, conn.transaction():
        token = await practice.open_bank(conn)
    who = await practice.find_visitor(pool, token)
    return {"token": token, **await practice.state(pool, who)}


@router.get("")
async def read_bank(request: Request, token: Token = None) -> dict[str, Any]:
    pool = _pool(request)
    return await practice.state(pool, await practice.find_visitor(pool, token))


@router.post("/customers", status_code=201)
async def add_customer(
    body: NewCustomer, request: Request, token: Token = None, key: Key = None
) -> JSONResponse:
    async def work(conn: Conn, who: int) -> dict[str, Any]:
        return await practice.add_customer(conn, who, body.name, body.kind, strategy(request))

    return await _write(request, token, key, body, work)


@router.post("/customers/{customer_id}/savings", status_code=201)
async def add_savings(
    customer_id: UrlId, body: Nothing, request: Request, token: Token = None, key: Key = None
) -> JSONResponse:
    async def work(conn: Conn, who: int) -> dict[str, Any]:
        return await practice.add_savings(conn, who, customer_id)

    return await _write(request, token, key, body, work)


async def _set_removed(
    request: Request, token: str | None, customer_id: int, removed: bool
) -> dict[str, Any]:
    pool, who = await _changing(request, token)
    async with pool.acquire() as conn, conn.transaction():
        await practice.set_removed(conn, who, customer_id, removed=removed)
    return await practice.state(pool, who)


@router.post("/customers/{customer_id}/remove")
async def remove(customer_id: UrlId, request: Request, token: Token = None) -> dict[str, Any]:
    return await _set_removed(request, token, customer_id, True)


@router.post("/customers/{customer_id}/restore")
async def restore(customer_id: UrlId, request: Request, token: Token = None) -> dict[str, Any]:
    return await _set_removed(request, token, customer_id, False)


@router.get("/customers/{customer_id}/payments")
async def read_payments(
    customer_id: UrlId,
    request: Request,
    token: Token = None,
    account_id: UrlId | None = None,
    direction: Literal["all", "in", "out"] = "all",
    search: Annotated[str, Query(max_length=60, pattern=r"^[^\x00]*$")] = "",
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    pool = _pool(request)
    who = await practice.find_visitor(pool, token)
    return await practice.payments(
        pool, who, customer_id, account_id=account_id, direction=direction, search=search.strip(),
        cursor=cursor, limit=limit,
    )  # fmt: skip


@router.post("/payments", status_code=201)
async def send(
    body: Payment, request: Request, token: Token = None, key: Key = None
) -> JSONResponse:
    async def work(conn: Conn, who: int) -> dict[str, Any]:
        return await practice.pay(
            conn,
            who,
            from_account_id=body.from_account_id,
            to_account_id=body.to_account_id,
            amount=body.amount,
            note=body.note,
            strategy=strategy(request),
        )

    return await _write(request, token, key, body, work)


@router.post("/decisions")
async def decide(body: Decided, request: Request, token: Token = None) -> dict[str, Any]:
    pool, who = await _changing(request, token)
    await practice.decide(pool, who, body.account_id, body.decision)
    return await practice.state(pool, who)


@router.post("/holds/{hold_id}")
async def review(
    hold_id: UrlId, body: Reviewed, request: Request, token: Token = None
) -> dict[str, Any]:
    pool, who = await _changing(request, token)
    async with pool.acquire() as conn, conn.transaction():
        await practice.review(conn, who, hold_id, body.decision)
    return await practice.state(pool, who)
