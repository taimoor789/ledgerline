"""Bank statements in, reconciliation results out."""

from dataclasses import dataclass
from datetime import date
from typing import Any

import asyncpg

from ledgerline.db import Conn
from ledgerline.ledger import audit
from ledgerline.ledger.errors import AccountNotFound, LedgerError, RequestError
from ledgerline.recon.match import PASSES, Pass, match


class PeriodAlreadyReconciled(LedgerError):
    code = "period_already_reconciled"


@dataclass(frozen=True)
class Line:
    posted_on: date
    amount: int  # signed from the holder's side: positive is money in
    description: str


async def reconcile(
    conn: Conn,
    *,
    account_id: int,
    period_from: date,
    period_to: date,
    lines: list[Line],
    passes: tuple[Pass, ...] = PASSES,
) -> dict[str, Any]:
    """Store a statement and match it. Never touches ledger entries or balances."""
    try:
        statement_id: int = await conn.fetchval(
            "INSERT INTO ledger.bank_statements (account_id, period_from, period_to)"
            " VALUES ($1, $2, $3) RETURNING id",
            account_id,
            period_from,
            period_to,
        )
    except asyncpg.ForeignKeyViolationError:
        raise AccountNotFound(f"account {account_id} not found") from None
    except asyncpg.ExclusionViolationError:
        raise PeriodAlreadyReconciled("a statement already covers some of these days") from None
    await conn.execute(
        """
        INSERT INTO ledger.bank_statement_lines
          (statement_id, line_no, posted_on, amount, description)
        SELECT $1, t.* FROM unnest($2::int[], $3::date[], $4::bigint[], $5::text[]) AS t
        """,
        statement_id,
        list(range(1, len(lines) + 1)),
        [x.posted_on for x in lines],
        [x.amount for x in lines],
        [x.description for x in lines],
    )
    counts = await match(conn, statement_id, passes=passes)
    body = {"statement_id": statement_id, "account_id": account_id, "counts": counts}
    await audit.record(conn, "api", "reconcile", f"statement:{statement_id}", body)
    return body


async def get(pool: asyncpg.Pool, statement_id: int) -> dict[str, Any]:
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        s = await conn.fetchrow(
            """
            SELECT s.id AS statement_id, s.account_id, a.currency, s.period_from, s.period_to
            FROM ledger.bank_statements s JOIN ledger.accounts a ON a.id = s.account_id
            WHERE s.id = $1
            """,
            statement_id,
        )
        if s is None:
            raise RequestError(404, "statement_not_found", f"statement {statement_id} not found")
        results = await conn.fetch(
            """
            SELECT r.status, l.line_no, l.posted_on, l.amount AS bank_amount, l.description,
                   r.entry_id, (e.effective_at AT TIME ZONE 'UTC')::date AS ledger_day,
                   p.amount AS ledger_amount, d.line_no AS duplicate_of_line, r.days_late,
                   r.difference
            FROM ledger.recon_results r
            LEFT JOIN ledger.bank_statement_lines l ON l.id = r.line_id
            LEFT JOIN ledger.bank_statement_lines d ON d.id = r.duplicate_of
            LEFT JOIN ledger.journal_entries e ON e.id = r.entry_id
            LEFT JOIN LATERAL (
              SELECT sum(CASE WHEN a.type IN ('asset', 'expense') THEN p.amount
                              ELSE -p.amount END)::bigint AS amount
              FROM ledger.postings p JOIN ledger.accounts a ON a.id = p.account_id
              WHERE p.entry_id = e.id AND p.effective_at = e.effective_at AND p.account_id = $2
            ) p ON true
            WHERE r.statement_id = $1
            ORDER BY l.line_no NULLS LAST, r.entry_id
            """,
            statement_id,
            s["account_id"],
        )
        notes = await conn.fetch(
            "SELECT id, run_id, body, created_at FROM ledger.recon_notes"
            " WHERE statement_id = $1 ORDER BY id",
            statement_id,
        )
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        **dict(s),
        "counts": counts,
        "results": [dict(r) for r in results],
        "notes": [dict(n) for n in notes],
    }
