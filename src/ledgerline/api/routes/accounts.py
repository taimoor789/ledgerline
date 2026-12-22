from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse

from ledgerline.api.deps import idempotent_write, pool
from ledgerline.api.schemas import AccountCreate
from ledgerline.db import Conn
from ledgerline.ledger import queries, service
from ledgerline.ledger.errors import RequestError

router = APIRouter(prefix="/accounts", tags=["accounts"])
KeyHeader = Annotated[str | None, Header(alias="Idempotency-Key")]
From = Annotated[datetime | None, Query(alias="from", description="inclusive, with time zone")]
To = Annotated[datetime | None, Query(alias="to", description="exclusive, with time zone")]


@router.post("", status_code=201)
async def create_account(
    request: Request, body: AccountCreate, idempotency_key: KeyHeader = None
) -> JSONResponse:
    async def work(conn: Conn) -> dict[str, object]:
        return await service.create_account(
            conn,
            external_ref=body.external_ref,
            account_type=body.type,
            currency=body.currency,
            allow_negative=body.allow_negative,
        )

    return await idempotent_write(request, idempotency_key, body, work)


@router.get("/{account_id}/balance")
async def get_balance(request: Request, account_id: int) -> JSONResponse:
    async with pool(request).acquire() as conn:
        return JSONResponse(await service.get_balance(conn, account_id))


def _aware(*times: datetime | None) -> None:
    if any(t is not None and t.tzinfo is None for t in times):
        raise RequestError(422, "invalid_range", "times need a time zone, e.g. 2022-09-01T00:00Z")


@router.get("/{account_id}/statement")
async def statement(
    request: Request,
    account_id: int,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    start: From = None,
    end: To = None,
) -> JSONResponse:
    _aware(start, end)
    async with pool(request).acquire() as conn:
        body = await queries.statement(
            conn, account_id, limit=limit, cursor=cursor, start=start, end=end
        )
    return JSONResponse(body)


@router.get("/{account_id}/activity")
async def activity(
    request: Request, account_id: int, start: From = None, end: To = None
) -> JSONResponse:
    _aware(start, end)
    async with pool(request).acquire() as conn:
        return JSONResponse(await queries.activity(conn, account_id, start=start, end=end))


@router.get("/{account_id}/counterparties")
async def counterparties(
    request: Request,
    account_id: int,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    start: From = None,
    end: To = None,
) -> JSONResponse:
    _aware(start, end)
    async with pool(request).acquire() as conn:
        body = await queries.counterparties(conn, account_id, limit=limit, start=start, end=end)
    return JSONResponse(body)
