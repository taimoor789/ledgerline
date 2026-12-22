"""The only code that writes ledger rows. Callers own the transaction."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg

from ledgerline.db import Conn
from ledgerline.ledger.concurrency import Strategy, VersionConflict
from ledgerline.ledger.errors import (
    AccountNotFound,
    AccountNotOpen,
    AlreadyReversed,
    CannotReverseReversal,
    CurrencyMismatch,
    DuplicateAccount,
    EntryNotFound,
    IncompatibleAccounts,
    InsufficientFunds,
    UnknownCurrency,
)
from ledgerline.money import AccountType, direction_of, normal_balance, normal_sign

ACTOR = "api"


@dataclass(frozen=True)
class Leg:
    account_id: int
    amount: int  # signed, debit-positive
    currency: str


@dataclass(frozen=True)
class _Account:
    type: AccountType
    currency: str
    status: str
    allow_negative: bool
    balance: int
    version: int


_READ = """
    SELECT a.id, a.type::text AS type, a.currency, a.status, a.allow_negative,
           b.balance, b.version
    FROM ledger.account_balances b
    JOIN ledger.accounts a ON a.id = b.account_id
    WHERE b.account_id = ANY($1::bigint[])
    ORDER BY b.account_id
"""
_READ_LOCKED = _READ.rstrip() + "\n    FOR UPDATE OF b\n"

_UPDATE = """
    UPDATE ledger.account_balances
    SET balance = balance + $2, version = version + 1, updated_at = now()
    WHERE account_id = $1
"""
_UPDATE_IF_VERSION = _UPDATE.rstrip() + " AND version = $3\n"


async def _read_accounts(conn: Conn, ids: list[int], *, lock: bool) -> dict[int, _Account]:
    # Locked reads lock rows in ascending id order, so transfers can't deadlock.
    rows = await conn.fetch(_READ_LOCKED if lock else _READ, sorted(ids))
    found = {
        int(r["id"]): _Account(
            type=AccountType(r["type"]),
            currency=str(r["currency"]),
            status=str(r["status"]),
            allow_negative=bool(r["allow_negative"]),
            balance=int(r["balance"]),
            version=int(r["version"]),
        )
        for r in rows
    }
    missing = sorted(set(ids) - found.keys())
    if missing:
        raise AccountNotFound(f"account {missing[0]} not found")
    return found


async def _apply_deltas(
    conn: Conn, accounts: dict[int, _Account], deltas: dict[int, int], strategy: Strategy
) -> None:
    # One row at a time in ascending id order: a fixed order means no deadlocks.
    for account_id in sorted(deltas):
        if strategy is Strategy.OPTIMISTIC:
            args = (account_id, deltas[account_id], accounts[account_id].version)
            status = await conn.execute(_UPDATE_IF_VERSION, *args)
        else:
            status = await conn.execute(_UPDATE, account_id, deltas[account_id])
        if status != "UPDATE 1":
            raise VersionConflict(f"account {account_id} changed concurrently")


def _check(accounts: dict[int, _Account], legs: list[Leg], deltas: dict[int, int]) -> None:
    for account_id in sorted(accounts):
        if accounts[account_id].status != "open":
            raise AccountNotOpen(f"account {account_id} is {accounts[account_id].status}")
    for leg in legs:
        have = accounts[leg.account_id].currency
        if have != leg.currency:
            raise CurrencyMismatch(f"account {leg.account_id} is {have}, not {leg.currency}")
    for account_id in sorted(deltas):
        acct = accounts[account_id]
        after = normal_balance(acct.type, acct.balance + deltas[account_id])
        if after < 0 and not acct.allow_negative:
            raise InsufficientFunds(f"account {account_id} would go to {after}")


async def post_entry(
    conn: Conn,
    *,
    legs: list[Leg],
    memo: str | None,
    effective_at: datetime | None,
    action: str,
    strategy: Strategy = Strategy.LOCKING,
    reverses_entry_id: int | None = None,
) -> dict[str, Any]:
    deltas: dict[int, int] = defaultdict(int)
    for leg in legs:
        deltas[leg.account_id] += leg.amount

    accounts = await _read_accounts(conn, list(deltas), lock=strategy is Strategy.LOCKING)
    _check(accounts, legs, deltas)
    # Balances first: under OPTIMISTIC and SERIALIZABLE a lost race fails before the inserts.
    await _apply_deltas(conn, accounts, deltas, strategy)

    try:
        entry = await conn.fetchrow(
            """
            INSERT INTO ledger.journal_entries (memo, effective_at, reverses_entry_id)
            VALUES ($1, COALESCE($2, now()), $3)
            RETURNING id, effective_at, created_at
            """,
            memo,
            effective_at,
            reverses_entry_id,
        )
    except asyncpg.UniqueViolationError:
        raise AlreadyReversed(f"entry {reverses_entry_id} is already reversed") from None
    assert entry is not None
    entry_id = int(entry["id"])

    await conn.execute(
        """
        INSERT INTO ledger.postings (entry_id, account_id, amount, currency, effective_at)
        SELECT $1, t.account_id, t.amount, t.currency, $5
        FROM unnest($2::bigint[], $3::bigint[], $4::text[]) AS t(account_id, amount, currency)
        """,
        entry_id,
        [leg.account_id for leg in legs],
        [leg.amount for leg in legs],
        [leg.currency for leg in legs],
        entry["effective_at"],
    )
    body = {
        "entry_id": entry_id,
        "memo": memo,
        "effective_at": entry["effective_at"].isoformat(),
        "created_at": entry["created_at"].isoformat(),
        "reverses_entry_id": reverses_entry_id,
        "postings": [
            {
                "account_id": leg.account_id,
                "direction": direction_of(leg.amount).value,
                "amount": abs(leg.amount),
                "currency": leg.currency,
            }
            for leg in legs
        ],
    }
    await _audit(conn, action, f"entry:{entry_id}", body)
    return body


async def _account_types(conn: Conn, ids: list[int]) -> dict[int, AccountType]:
    # Unlocked read is safe: the writer role can't UPDATE accounts, so type never changes.
    rows = await conn.fetch(
        "SELECT id, type::text AS type FROM ledger.accounts WHERE id = ANY($1::bigint[])", ids
    )
    found = {int(r["id"]): AccountType(r["type"]) for r in rows}
    for account_id in ids:
        if account_id not in found:
            raise AccountNotFound(f"account {account_id} not found")
    return found


async def transfer(
    conn: Conn,
    *,
    from_account_id: int,
    to_account_id: int,
    amount: int,
    currency: str,
    memo: str | None,
    effective_at: datetime | None,
    strategy: Strategy = Strategy.LOCKING,
) -> dict[str, Any]:
    """Move `amount` of normal-side balance from one account to another of the same side."""
    types = await _account_types(conn, [from_account_id, to_account_id])
    sign = normal_sign(types[from_account_id])
    if normal_sign(types[to_account_id]) != sign:
        raise IncompatibleAccounts("transfers need accounts on the same normal side; use /entries")
    legs = [
        Leg(from_account_id, -sign * amount, currency),
        Leg(to_account_id, sign * amount, currency),
    ]
    return await post_entry(
        conn,
        legs=legs,
        memo=memo,
        effective_at=effective_at,
        action="transfer",
        strategy=strategy,
    )


async def _raise_if_reversed(conn: Conn, entry_id: int) -> None:
    if await conn.fetchval(
        "SELECT 1 FROM ledger.journal_entries WHERE reverses_entry_id = $1", entry_id
    ):
        raise AlreadyReversed(f"entry {entry_id} is already reversed")


async def reverse(
    conn: Conn, *, entry_id: int, memo: str | None, strategy: Strategy = Strategy.LOCKING
) -> dict[str, Any]:
    original = await conn.fetchrow(
        "SELECT effective_at, reverses_entry_id FROM ledger.journal_entries WHERE id = $1",
        entry_id,
    )
    if original is None:
        raise EntryNotFound(f"entry {entry_id} not found")
    if original["reverses_entry_id"] is not None:
        raise CannotReverseReversal(f"entry {entry_id} is itself a reversal")
    await _raise_if_reversed(conn, entry_id)

    postings = await conn.fetch(
        """
        SELECT account_id, amount, currency FROM ledger.postings
        WHERE entry_id = $1 AND effective_at = $2
        ORDER BY id
        """,
        entry_id,
        original["effective_at"],
    )
    legs = [Leg(int(p["account_id"]), -int(p["amount"]), str(p["currency"])) for p in postings]

    if strategy is Strategy.LOCKING:
        # A concurrent reversal holds these locks until it commits, so re-check once we hold
        # them, or the loser fails on funds and stores the wrong final answer. The other
        # strategies abort the loser instead, and its retry stops at the early check.
        await _read_accounts(conn, [leg.account_id for leg in legs], lock=True)
        await _raise_if_reversed(conn, entry_id)

    return await post_entry(
        conn,
        legs=legs,
        memo=memo if memo is not None else f"reversal of entry {entry_id}",
        effective_at=None,
        action="reverse",
        strategy=strategy,
        reverses_entry_id=entry_id,
    )


async def create_account(
    conn: Conn,
    *,
    external_ref: str,
    account_type: AccountType,
    currency: str,
    allow_negative: bool,
) -> dict[str, Any]:
    try:
        row = await conn.fetchrow(
            """
            INSERT INTO ledger.accounts (external_ref, type, currency, allow_negative)
            VALUES ($1, $2::ledger.account_type, $3, $4)
            RETURNING id, status, created_at
            """,
            external_ref,
            account_type.value,
            currency,
            allow_negative,
        )
    except asyncpg.UniqueViolationError:
        raise DuplicateAccount(f"account {external_ref!r} already exists") from None
    except asyncpg.ForeignKeyViolationError:
        raise UnknownCurrency(f"currency {currency!r} is not supported") from None
    assert row is not None
    account_id = int(row["id"])
    await conn.execute(
        "INSERT INTO ledger.account_balances (account_id, balance, updated_at)"
        " VALUES ($1, 0, now())",
        account_id,
    )
    body = {
        "id": account_id,
        "external_ref": external_ref,
        "type": account_type.value,
        "currency": currency,
        "status": str(row["status"]),
        "allow_negative": allow_negative,
        "created_at": row["created_at"].isoformat(),
    }
    await _audit(conn, "create_account", f"account:{account_id}", body)
    return body


async def get_balance(conn: Conn, account_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(
        """
        SELECT a.type::text AS type, a.currency, b.balance, b.updated_at
        FROM ledger.accounts a JOIN ledger.account_balances b ON b.account_id = a.id
        WHERE a.id = $1
        """,
        account_id,
    )
    if row is None:
        raise AccountNotFound(f"account {account_id} not found")
    return {
        "account_id": account_id,
        "currency": str(row["currency"]),
        "balance": normal_balance(AccountType(row["type"]), int(row["balance"])),
        "updated_at": row["updated_at"].isoformat(),
    }


async def _audit(conn: Conn, action: str, target: str, payload: Any) -> None:
    await conn.execute(
        "INSERT INTO ledger.audit_log (actor, action, target, payload) VALUES ($1, $2, $3, $4)",
        ACTOR,
        action,
        target,
        payload,
    )
