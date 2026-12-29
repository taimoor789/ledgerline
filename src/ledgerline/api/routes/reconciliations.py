from datetime import date
from typing import Annotated, Any, Self

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from ledgerline.api.deps import idempotent_write, pool
from ledgerline.api.schemas import Id
from ledgerline.bank import names
from ledgerline.db import Conn
from ledgerline.recon import statements

MAX_DAYS = 62
# Same ceiling as bulk-loaded amounts: exact in every JSON client.
MAX_AMOUNT = 2**53 - 1

router = APIRouter(prefix="/reconciliations", tags=["reconciliation"])


class LineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    posted_on: date
    # Signed minor units: positive is money into the account.
    amount: Annotated[StrictInt, Field(ge=-MAX_AMOUNT, le=MAX_AMOUNT)]
    description: Annotated[StrictStr, Field(max_length=300, pattern=r"^[^\x00]*$")]

    @model_validator(mode="after")
    def _not_zero(self) -> Self:
        if self.amount == 0:
            raise ValueError("amount can't be zero")
        return self


class StatementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: Annotated[Id, Field(lt=2**63)]
    period_from: date
    period_to: date
    lines: Annotated[list[LineIn], Field(max_length=1_000)]

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if not 0 <= (self.period_to - self.period_from).days < MAX_DAYS:
            raise ValueError(f"the period must be 1 to {MAX_DAYS} days")
        if any(not self.period_from <= x.posted_on <= self.period_to for x in self.lines):
            raise ValueError("a line is dated outside the period")
        return self


@router.post("")
async def create(
    body: StatementIn, request: Request, idempotency_key: Annotated[str | None, Header()] = None
) -> JSONResponse:
    async def work(conn: Conn) -> dict[str, Any]:
        return await statements.reconcile(
            conn,
            account_id=body.account_id,
            period_from=body.period_from,
            period_to=body.period_to,
            lines=[statements.Line(x.posted_on, x.amount, x.description) for x in body.lines],
        )

    return await idempotent_write(request, idempotency_key, body, work)


@router.get("/{statement_id}")
async def read(statement_id: int, request: Request) -> dict[str, Any]:
    found = await statements.get(pool(request), statement_id)
    return await names.in_statement(pool(request), found)
