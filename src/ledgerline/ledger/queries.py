"""Read-side queries: statements, daily activity, counterparties."""

import base64
import binascii
from datetime import UTC, datetime
from typing import Any

from ledgerline.db import Conn
from ledgerline.ledger.errors import AccountNotFound, RequestError
from ledgerline.money import AccountType, direction_of, normal_sign

# Open time bounds; real bounds still let Postgres prune partitions.
EARLIEST = datetime(1, 1, 1, tzinfo=UTC)
LATEST = datetime(9999, 12, 31, tzinfo=UTC)
MAX_ID = 2**63 - 1

_STATEMENT = """
    SELECT id, entry_id, effective_at, amount
    FROM ledger.postings
    WHERE account_id = $1 AND effective_at >= $2 AND effective_at < $3
      AND (effective_at, id) < ($4, $5)
    ORDER BY effective_at DESC, id DESC
    LIMIT $6
"""

_ACTIVITY = """
    SELECT (effective_at AT TIME ZONE 'UTC')::date AS day, count(*) AS postings,
           coalesce(sum(amount) FILTER (WHERE amount > 0), 0) AS debits,
           coalesce(-sum(amount) FILTER (WHERE amount < 0), 0) AS credits
    FROM ledger.postings
    WHERE account_id = $1 AND effective_at >= $2 AND effective_at < $3
    GROUP BY 1
    ORDER BY 1
"""

# Other customer accounts in the same entries. Equity accounts (funding, FX clearing)
# are plumbing, not counterparties. Amounts are the account's own postings.
_COUNTERPARTIES = """
    SELECT x.account_id, a.external_ref, count(DISTINCT x.entry_id) AS entries,
           coalesce(sum(x.amount) FILTER (WHERE x.amount > 0), 0) AS debits,
           coalesce(-sum(x.amount) FILTER (WHERE x.amount < 0), 0) AS credits
    FROM (
      SELECT DISTINCT p.id, p.entry_id, p.amount, o.account_id
      FROM ledger.postings p
      JOIN ledger.postings o
        ON o.entry_id = p.entry_id AND o.effective_at = p.effective_at
       AND o.account_id <> p.account_id
      WHERE p.account_id = $1 AND p.effective_at >= $2 AND p.effective_at < $3
    ) x
    JOIN ledger.accounts a ON a.id = x.account_id AND a.type <> 'equity'
    GROUP BY x.account_id, a.external_ref
    ORDER BY sum(abs(x.amount)) DESC, x.account_id
    LIMIT $4
"""


async def _fetch(conn: Conn, sql: str, *args: Any) -> list[Any]:
    # Plan with the real values. A cached generic plan can't tell a 170k-posting account
    # from a 2-posting one, and sorted every posting instead of merging partitions.
    async with conn.transaction(readonly=True):
        await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")
        return list(await conn.fetch(sql, *args))


def encode_cursor(effective_at: datetime, posting_id: int) -> str:
    raw = f"{effective_at.isoformat()}|{posting_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        at, posting_id = raw.split("|")
        when = datetime.fromisoformat(at)
        if when.tzinfo is None:
            raise ValueError("naive time")
        return when, int(posting_id)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        raise RequestError(422, "invalid_cursor", "cursor is not one this API issued") from None


def _bounds(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    lo, hi = start or EARLIEST, end or LATEST
    if lo >= hi:
        raise RequestError(422, "invalid_range", "'from' must be before 'to'")
    return lo, hi


async def _account(conn: Conn, account_id: int) -> tuple[AccountType, str]:
    row = await conn.fetchrow(
        "SELECT type::text AS type, currency FROM ledger.accounts WHERE id = $1", account_id
    )
    if row is None:
        raise AccountNotFound(f"account {account_id} not found")
    return AccountType(row["type"]), str(row["currency"])


async def statement(
    conn: Conn,
    account_id: int,
    *,
    limit: int,
    cursor: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, Any]:
    """Postings newest first. Keyset pagination: each page costs the same however deep."""
    _, currency = await _account(conn, account_id)
    lo, hi = _bounds(start, end)
    after_at, after_id = decode_cursor(cursor) if cursor else (LATEST, MAX_ID)
    rows = await _fetch(conn, _STATEMENT, account_id, lo, hi, after_at, after_id, limit + 1)
    page = rows[:limit]
    more = len(rows) > limit
    return {
        "account_id": account_id,
        "currency": currency,
        "items": [
            {
                "posting_id": r["id"],
                "entry_id": r["entry_id"],
                "effective_at": r["effective_at"].isoformat(),
                "direction": direction_of(r["amount"]).value,
                "amount": abs(r["amount"]),
            }
            for r in page
        ],
        "next_cursor": encode_cursor(page[-1]["effective_at"], page[-1]["id"]) if more else None,
    }


async def activity(
    conn: Conn, account_id: int, *, start: datetime | None = None, end: datetime | None = None
) -> dict[str, Any]:
    """Per UTC day: postings, debits, credits, and the net change on the holder's side."""
    account_type, currency = await _account(conn, account_id)
    lo, hi = _bounds(start, end)
    sign = normal_sign(account_type)
    rows = await _fetch(conn, _ACTIVITY, account_id, lo, hi)
    return {
        "account_id": account_id,
        "currency": currency,
        "days": [
            {
                "day": r["day"].isoformat(),
                "postings": r["postings"],
                "debits": int(r["debits"]),
                "credits": int(r["credits"]),
                "net": sign * (int(r["debits"]) - int(r["credits"])),
            }
            for r in rows
        ],
    }


async def counterparties(
    conn: Conn,
    account_id: int,
    *,
    limit: int,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, Any]:
    """Accounts this one traded with, largest volume first, in this account's currency."""
    _, currency = await _account(conn, account_id)
    lo, hi = _bounds(start, end)
    rows = await _fetch(conn, _COUNTERPARTIES, account_id, lo, hi, limit)
    return {
        "account_id": account_id,
        "currency": currency,
        "counterparties": [
            {
                "account_id": r["account_id"],
                "external_ref": r["external_ref"],
                "entries": r["entries"],
                "debits": int(r["debits"]),
                "credits": int(r["credits"]),
            }
            for r in rows
        ],
    }
