"""Practice banks: every visitor gets a few customers whose money moves through the real ledger.

They live in their own database, so nothing a visitor types can reach the AI agent's.
"""

import hashlib
import secrets
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal

import asyncpg

from ledgerline.db import Conn
from ledgerline.ledger import audit, service
from ledgerline.ledger.concurrency import Strategy
from ledgerline.ledger.errors import AccountNotFound, LedgerError, RequestError
from ledgerline.ledger.queries import LATEST, MAX_ID, decode_cursor, encode_cursor
from ledgerline.money import AccountType

type Kind = Literal["personal", "business"]
type Review = Literal["approve", "block"]
type Decision = Literal["new", "escalated", "fine"]

MAX_CUSTOMERS = 6
MAX_CUSTOMERS_EVER = 30  # removed ones still take up space
MAX_PAYMENTS_A_DAY = 20
MAX_DECISIONS = 50
CURRENCY = "USD"
WELCOME = 100_000
HOLD_FROM = 200_000  # payments this large wait for staff
MAX_HOLDS_SHOWN = 20

# key: name, and whether visitors can pay it.
OUTSIDE = {
    "bank": ("Ledgerline", False),
    "held": ("Held for review", False),
    "bakery": ("Corner Bakery", False),
    "market": ("Greenleaf Market", False),
    "transit": ("Metro Transit", False),
    "studio": ("Harbor Design Studio", False),
    "power": ("City Power & Water", False),
    "cards": ("Card sales", False),
    "rent": ("Riverside Lettings", True),
    "dental": ("Elm Street Dental", True),
    "parts": ("Hale Bicycle Parts", True),
}

CUSTOMERS: tuple[tuple[str, str, Kind], ...] = (
    ("maya", "Maya Okafor", "personal"),
    ("tomas", "Tomás Reyes", "personal"),
    ("north", "Northgate Cycles", "business"),
)
# What each account holds once the history below has run.
BALANCES = {
    "maya": 328_417,
    "maya+": 1_265_000,
    "tomas": 91_240,
    "north": 4_816_255,
    "north+": 1_190_000,
}  # "+" is the customer's savings
# Days ago, time, from, to, cents, note.
HISTORY: tuple[tuple[int, str, str, str, int, str], ...] = (
    (38, "07:00", "maya", "maya+", 40_000, "Monthly saving"),
    (28, "23:55", "bank", "maya+", 3_104, "Interest"),
    (27, "08:00", "maya", "rent", 165_000, "Monthly rent"),
    (27, "08:01", "tomas", "rent", 98_000, "Monthly rent"),
    (27, "08:02", "north", "rent", 420_000, "Shop rent"),
    (27, "08:05", "north", "north+", 170_000, "Monthly saving"),
    (12, "10:22", "maya", "power", 13_418, "Bill payment"),
    (10, "13:14", "north", "parts", 362_210, "Invoice 2081"),
    (9, "07:00", "maya", "maya+", 40_000, "Monthly saving"),
    (8, "09:00", "north", "tomas", 48_000, "Wages"),
    (7, "14:31", "maya", "north", 9_500, "Brake service"),
    (5, "09:00", "studio", "maya", 312_000, "Salary"),
    (4, "08:15", "maya", "transit", 275, "Card payment"),
    (4, "16:30", "cards", "north", 187_425, "Daily total"),
    (4, "17:48", "tomas", "market", 4_219, "Card payment"),
    (3, "11:05", "tomas", "maya", 6_400, "Concert tickets"),
    (3, "16:30", "cards", "north", 231_840, "Daily total"),
    (3, "18:40", "maya", "market", 8_632, "Card payment"),
    (1, "09:12", "maya", "bakery", 1_185, "Card payment"),
)
OPENED_DAYS_AGO = 60


class LimitReached(LedgerError):
    code = "limit_reached"


class CustomerNotFound(LedgerError):
    status = 404
    code = "customer_not_found"


class HoldNotFound(LedgerError):
    status = 404
    code = "hold_not_found"


class HoldDecided(LedgerError):
    code = "hold_decided"


class SavingsExists(LedgerError):
    code = "savings_exists"


def opening() -> dict[str, int]:
    """The first deposit into each account, so the history ends at BALANCES."""
    left = defaultdict(int, BALANCES)
    for _, _, source, target, amount, _ in HISTORY:
        left[source] += amount
        left[target] -= amount
    return {k: left[k] for k in BALANCES}


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def find_visitor(pool: asyncpg.Pool, token: str | None) -> int:
    found = token and await pool.fetchval(
        "SELECT id FROM bank.visitors WHERE token_hash = $1", _hash(token)
    )
    if not found:
        raise RequestError(401, "unknown_visitor", "this practice bank doesn't exist")
    return int(found)


async def open_bank(conn: Conn) -> str:
    """A new visitor with the starting customers and their history. Returns the visitor's token."""
    token = secrets.token_urlsafe(32)
    visitor = await conn.fetchval(
        "INSERT INTO bank.visitors (token_hash) VALUES ($1) RETURNING id", _hash(token)
    )
    ids = await _outside(conn)
    for key, name, kind in CUSTOMERS:
        customer = await _insert_customer(conn, visitor, name, kind)
        ids[key] = await _open_account(conn, visitor, customer, "checking")
        if f"{key}+" in BALANCES:
            ids[f"{key}+"] = await _open_account(conn, visitor, customer, "savings")
    today = datetime.now(UTC).date()
    deposits = [
        (OPENED_DAYS_AGO, "09:00", "bank", key, amount, "Opening deposit")
        for key, amount in opening().items()
    ]
    for days, at, source, target, amount, note in [*deposits, *HISTORY]:
        await _move(
            conn, ids[source], ids[target], amount, note,
            datetime.combine(today - timedelta(days=days), time.fromisoformat(at), UTC),
        )  # fmt: skip
    return token


async def _outside(conn: Conn) -> dict[str, int]:
    ids = await _outside_ids(conn)
    # The history touches these in no fixed order, so take every lock first, in id order.
    await conn.execute(
        "SELECT 1 FROM ledger.account_balances WHERE account_id = ANY($1::bigint[])"
        " ORDER BY account_id FOR UPDATE",
        list(ids.values()),
    )
    return ids


async def _outside_ids(conn: Conn) -> dict[str, int]:
    rows = await conn.fetch("SELECT key, account_id FROM bank.outside_accounts")
    if len(rows) < len(OUTSIDE):
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('bank.outside_accounts'))")
        rows = await conn.fetch("SELECT key, account_id FROM bank.outside_accounts")
        have = {r["key"] for r in rows}
        for key, (name, payable) in OUTSIDE.items():
            if key not in have:
                await conn.execute(
                    "INSERT INTO bank.outside_accounts (account_id, key, name, payable)"
                    " VALUES ($1, $2, $3, $4)",
                    await _ledger_account(conn, f"outside:{key}", allow_negative=key != "held"),
                    key,
                    name,
                    payable,
                )
        rows = await conn.fetch("SELECT key, account_id FROM bank.outside_accounts")
    return {r["key"]: int(r["account_id"]) for r in rows}


async def _ledger_account(conn: Conn, ref: str, *, allow_negative: bool = False) -> int:
    made = await service.create_account(
        conn,
        external_ref=ref,
        account_type=AccountType.LIABILITY,
        currency=CURRENCY,
        allow_negative=allow_negative,
    )
    return int(made["id"])


async def _insert_customer(conn: Conn, visitor: int, name: str, kind: str) -> int:
    made: int = await conn.fetchval(
        "INSERT INTO bank.customers (visitor_id, name, kind) VALUES ($1, $2, $3) RETURNING id",
        visitor,
        name,
        kind,
    )
    return made


async def _open_account(conn: Conn, visitor: int, customer: int, kind: str) -> int:
    account = await _ledger_account(conn, f"visitor:{visitor}:{customer}:{kind}")
    await conn.execute(
        "INSERT INTO bank.customer_accounts (account_id, customer_id, kind) VALUES ($1, $2, $3)",
        account,
        customer,
        kind,
    )
    return account


async def _move(
    conn: Conn,
    source: int,
    target: int,
    amount: int,
    note: str | None,
    at: datetime | None = None,
    strategy: Strategy = Strategy.LOCKING,
) -> dict[str, Any]:
    return await service.transfer(
        conn,
        from_account_id=source,
        to_account_id=target,
        amount=amount,
        currency=CURRENCY,
        memo=note,
        effective_at=at,
        strategy=strategy,
    )


async def _lock_visitor(conn: Conn, visitor: int) -> None:
    # One change at a time per visitor, so two at once can't both slip under a limit.
    await conn.execute("SELECT 1 FROM bank.visitors WHERE id = $1 FOR UPDATE", visitor)


async def add_customer(
    conn: Conn, visitor: int, name: str, kind: Kind, strategy: Strategy
) -> dict[str, Any]:
    await _lock_visitor(conn, visitor)
    await _check_room(conn, visitor)
    ever = await conn.fetchval("SELECT count(*) FROM bank.customers WHERE visitor_id = $1", visitor)
    if ever >= MAX_CUSTOMERS_EVER:
        raise LimitReached("You've added as many customers as this demo allows.")
    customer = await _insert_customer(conn, visitor, name, kind)
    account = await _open_account(conn, visitor, customer, "checking")
    bank = await conn.fetchval("SELECT account_id FROM bank.outside_accounts WHERE key = 'bank'")
    await _move(conn, bank, account, WELCOME, "Welcome money", strategy=strategy)
    return {"customer_id": customer, "account_id": account}


async def _check_room(conn: Conn, visitor: int) -> None:
    active = await conn.fetchval(
        "SELECT count(*) FROM bank.customers WHERE visitor_id = $1 AND removed_at IS NULL", visitor
    )
    if active >= MAX_CUSTOMERS:
        raise LimitReached(f"You can have {MAX_CUSTOMERS} customers. Remove one to add another.")


async def set_removed(conn: Conn, visitor: int, customer: int, *, removed: bool) -> None:
    await _lock_visitor(conn, visitor)
    if not removed:
        await _check_room(conn, visitor)
    done = await conn.execute(
        "UPDATE bank.customers SET removed_at = CASE WHEN $3 THEN now() END"
        " WHERE id = $1 AND visitor_id = $2 AND (removed_at IS NULL) = $3",
        customer,
        visitor,
        removed,
    )
    if done != "UPDATE 1":
        raise CustomerNotFound("customer not found")
    action = "remove_customer" if removed else "restore_customer"
    await audit.record(conn, f"visitor:{visitor}", action, f"customer:{customer}", {})


async def add_savings(conn: Conn, visitor: int, customer: int) -> dict[str, Any]:
    await _lock_visitor(conn, visitor)
    kinds = await conn.fetch(
        """
        SELECT a.kind FROM bank.customers c JOIN bank.customer_accounts a ON a.customer_id = c.id
        WHERE c.id = $1 AND c.visitor_id = $2 AND c.removed_at IS NULL
        """,
        customer,
        visitor,
    )
    if not kinds:
        raise CustomerNotFound("customer not found")
    if any(r["kind"] == "savings" for r in kinds):
        raise SavingsExists("This customer already has a savings account.")
    return {"account_id": await _open_account(conn, visitor, customer, "savings")}


async def pay(
    conn: Conn,
    visitor: int,
    *,
    from_account_id: int,
    to_account_id: int,
    amount: int,
    note: str | None,
    strategy: Strategy,
) -> dict[str, Any]:
    # This also locks the visitor. A refused payment rolls the count back.
    sent = await conn.fetchval(
        """
        UPDATE bank.visitors
        SET payments = CASE WHEN pay_day = (now() AT TIME ZONE 'UTC')::date
                            THEN payments + 1 ELSE 1 END,
            pay_day = (now() AT TIME ZONE 'UTC')::date
        WHERE id = $1 RETURNING payments
        """,
        visitor,
    )
    if sent > MAX_PAYMENTS_A_DAY:
        now = datetime.now(UTC)
        midnight = datetime.combine(now.date() + timedelta(days=1), time(), UTC)
        raise RequestError(
            429,
            "daily_limit",
            f"You can send {MAX_PAYMENTS_A_DAY} payments a day in this demo.",
            {"Retry-After": str(int((midnight - now).total_seconds()) + 1)},
        )
    own = {
        r["account_id"]: r["customer_id"]
        for r in await conn.fetch(
            """
            SELECT a.account_id, a.customer_id FROM bank.customer_accounts a
            JOIN bank.customers c ON c.id = a.customer_id
            WHERE c.visitor_id = $1 AND c.removed_at IS NULL
            """,
            visitor,
        )
    }
    if from_account_id not in own:
        raise AccountNotFound(f"account {from_account_id} not found")
    if to_account_id not in own and not await conn.fetchval(
        "SELECT payable FROM bank.outside_accounts WHERE account_id = $1", to_account_id
    ):
        raise AccountNotFound(f"account {to_account_id} not found")
    # Moving money between your own accounts is never held.
    if amount >= HOLD_FROM and own[from_account_id] != own.get(to_account_id):
        return await _hold(conn, visitor, from_account_id, to_account_id, amount, note, strategy)
    sent_now = await _move(conn, from_account_id, to_account_id, amount, note, strategy=strategy)
    return {**sent_now, "held": False}


# Payments to someone else that went through, a held one counting as paid to its real receiver.
_BEFORE = """
WITH paid AS (
  SELECT p.amount, coalesce(h.to_account_id, o.account_id) AS to_account_id
  FROM ledger.postings p
  JOIN ledger.postings o ON o.entry_id = p.entry_id AND o.effective_at = p.effective_at
    AND o.account_id <> p.account_id
  LEFT JOIN bank.holds h ON h.entry_id = p.entry_id
  WHERE p.account_id = $1 AND p.amount > 0 AND coalesce(h.status, 'approved') = 'approved'
)
SELECT coalesce(max(amount), 0) AS largest, count(*) FILTER (WHERE to_account_id = $2) AS times
FROM paid
WHERE to_account_id NOT IN (
  SELECT b.account_id FROM bank.customer_accounts a
  JOIN bank.customer_accounts b ON b.customer_id = a.customer_id WHERE a.account_id = $1
)
"""


async def _hold(
    conn: Conn,
    visitor: int,
    source: int,
    target: int,
    amount: int,
    note: str | None,
    strategy: Strategy,
) -> dict[str, Any]:
    """Take the money out of the sender's account now, so it can't be spent while it waits."""
    before = await conn.fetchrow(_BEFORE, source, target)
    assert before is not None
    held = (await _outside_ids(conn))["held"]
    moved = await _move(conn, source, held, amount, note, strategy=strategy)
    hold = await conn.fetchval(
        """
        INSERT INTO bank.holds (visitor_id, from_account_id, to_account_id, amount, note,
                                largest_before, paid_before, entry_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id
        """,
        visitor, source, target, amount, note, before["largest"], before["times"],
        moved["entry_id"],
    )  # fmt: skip
    await audit.record(conn, f"visitor:{visitor}", "hold_payment", f"hold:{hold}", {})
    return {**moved, "held": True}


async def review(conn: Conn, visitor: int, hold: int, decision: Review) -> None:
    """Send a held payment on, or give it back. Repeating the same decision changes nothing."""
    await _lock_visitor(conn, visitor)
    found = await conn.fetchrow(
        "SELECT * FROM bank.holds WHERE id = $1 AND visitor_id = $2 FOR UPDATE", hold, visitor
    )
    if found is None:
        raise HoldNotFound("held payment not found")
    status = "approved" if decision == "approve" else "blocked"
    if found["status"] == status:
        return
    if found["status"] != "held":
        raise HoldDecided(f"This payment was already {found['status']}.")
    held = (await _outside_ids(conn))["held"]
    target = found["to_account_id"] if decision == "approve" else found["from_account_id"]
    moved = await _move(conn, held, target, found["amount"], found["note"])
    await conn.execute(
        "UPDATE bank.holds SET status = $2, result_entry_id = $3, decided_at = now() WHERE id = $1",
        hold,
        status,
        moved["entry_id"],
    )
    await audit.record(conn, f"visitor:{visitor}", f"{decision}_payment", f"hold:{hold}", {})


async def decide(pool: asyncpg.Pool, visitor: int, account_id: int, decision: Decision) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await _lock_visitor(conn, visitor)
        await conn.execute(
            """
            INSERT INTO bank.decisions (visitor_id, account_id, decision) VALUES ($1, $2, $3)
            ON CONFLICT (visitor_id, account_id)
            DO UPDATE SET decision = excluded.decision, decided_at = now()
            """,
            visitor,
            account_id,
            decision,
        )
        made = await conn.fetchval(
            "SELECT count(*) FROM bank.decisions WHERE visitor_id = $1", visitor
        )
        if made > MAX_DECISIONS:
            raise LimitReached("You've made as many decisions as this demo allows.")
        payload = {"decision": decision}
        await audit.record(conn, f"visitor:{visitor}", "decide", f"account:{account_id}", payload)


def last_four(account_id: int) -> str:
    return str(1000 + account_id * 7919 % 9000)


def label(customer_kind: str, account_kind: str) -> str:
    if account_kind == "savings":
        return "Savings"
    return "Business checking" if customer_kind == "business" else "Everyday checking"


# Undecided ones first, so the limit can't hide them.
_HOLDS = """
SELECT h.id, h.amount, h.note, h.status, h.largest_before, h.paid_before, h.created_at,
       s.name AS from_name, coalesce(r.name, x.name) AS to_name
FROM bank.holds h
JOIN bank.customer_accounts sa ON sa.account_id = h.from_account_id
JOIN bank.customers s ON s.id = sa.customer_id
LEFT JOIN bank.customer_accounts ra ON ra.account_id = h.to_account_id
LEFT JOIN bank.customers r ON r.id = ra.customer_id
LEFT JOIN bank.outside_accounts x ON x.account_id = h.to_account_id
WHERE h.visitor_id = $1
ORDER BY h.status = 'held' DESC, h.id DESC
LIMIT $2
"""


async def state(pool: asyncpg.Pool, visitor: int) -> dict[str, Any]:
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        rows = await conn.fetch(
            """
            SELECT c.id, c.name, c.kind, a.account_id, a.kind AS account_kind,
                   -b.balance AS balance
            FROM bank.customers c
            JOIN bank.customer_accounts a ON a.customer_id = c.id
            JOIN ledger.account_balances b ON b.account_id = a.account_id
            WHERE c.visitor_id = $1 AND c.removed_at IS NULL
            ORDER BY c.id, a.kind
            """,
            visitor,
        )
        payees = await conn.fetch(
            "SELECT account_id, name FROM bank.outside_accounts WHERE payable ORDER BY name"
        )
        decided = await conn.fetch(
            "SELECT account_id, decision FROM bank.decisions WHERE visitor_id = $1", visitor
        )
        holds = await conn.fetch(_HOLDS, visitor, MAX_HOLDS_SHOWN)
    customers: dict[int, dict[str, Any]] = {}
    for r in rows:
        c = customers.setdefault(
            r["id"], {"id": r["id"], "name": r["name"], "kind": r["kind"], "accounts": []}
        )
        c["accounts"].append(
            {
                "id": r["account_id"],
                "kind": r["account_kind"],
                "label": label(r["kind"], r["account_kind"]),
                "last_four": last_four(r["account_id"]),
                "balance": r["balance"],
            }
        )
    return {
        "customers": list(customers.values()),
        "payees": [
            {"id": p["account_id"], "name": p["name"], "last_four": last_four(p["account_id"])}
            for p in payees
        ],
        "decisions": {str(d["account_id"]): d["decision"] for d in decided},
        "max_customers": MAX_CUSTOMERS,
        "hold_from": HOLD_FROM,
        "holds": [{**h, "created_at": h["created_at"].isoformat()} for h in holds],
    }


# Balances are added up from the first payment on, so every page shows the true one.
_PAYMENTS = """
WITH mine AS (
  SELECT a.account_id, a.customer_id
  FROM bank.customer_accounts a JOIN bank.customers c ON c.id = a.customer_id
  WHERE c.visitor_id = $1 AND c.removed_at IS NULL AND c.id = $2
    AND ($3::bigint IS NULL OR a.account_id = $3)
), moves AS (
  SELECT p.id, p.entry_id, p.account_id, m.customer_id, p.effective_at, -p.amount AS amount,
         sum(-p.amount) OVER (PARTITION BY p.account_id ORDER BY p.effective_at, p.id)::bigint
           AS balance
  FROM mine m JOIN ledger.postings p ON p.account_id = m.account_id
), named AS (
  SELECT m.*, e.memo, x.name AS outside,
         CASE WHEN h.entry_id = m.entry_id THEN h.status
              WHEN h.status = 'blocked' THEN 'returned' END AS hold,
         c.id AS other_customer, c.name AS other_name,
         c.kind AS other_kind, oa.kind AS other_account_kind
  FROM moves m
  JOIN ledger.journal_entries e ON e.id = m.entry_id
  JOIN ledger.postings o ON o.entry_id = m.entry_id AND o.effective_at = m.effective_at
    AND o.account_id <> m.account_id
  LEFT JOIN bank.holds h ON h.entry_id = m.entry_id OR h.result_entry_id = m.entry_id
  -- For a held payment, show the person at the other end instead of the account it waits in.
  CROSS JOIN LATERAL (
    SELECT CASE WHEN h.id IS NULL THEN o.account_id
                WHEN h.from_account_id = m.account_id THEN h.to_account_id
                ELSE h.from_account_id END AS account_id
  ) other
  LEFT JOIN bank.outside_accounts x ON x.account_id = other.account_id
  LEFT JOIN bank.customer_accounts oa ON oa.account_id = other.account_id
  LEFT JOIN bank.customers c ON c.id = oa.customer_id
)
SELECT * FROM named
WHERE (effective_at, id) < ($4, $5)
  AND ($6 = 'all' OR ($6 = 'in') = (amount > 0))
  AND strpos(lower(concat_ws(' ', coalesce(outside, other_name), memo,
    CASE WHEN other_customer = customer_id THEN other_account_kind END)), lower($7)) > 0
ORDER BY effective_at DESC, id DESC
LIMIT $8
"""


async def payments(
    pool: asyncpg.Pool,
    visitor: int,
    customer: int,
    *,
    account_id: int | None,
    direction: Literal["all", "in", "out"],
    search: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    at, last = decode_cursor(cursor) if cursor else (LATEST, MAX_ID)
    rows = await pool.fetch(
        _PAYMENTS, visitor, customer, account_id, at, last, direction, search, limit + 1
    )
    page = rows[:limit]

    def who(r: asyncpg.Record) -> str:
        if r["other_customer"] == r["customer_id"]:
            return label(r["other_kind"], r["other_account_kind"])
        return str(r["outside"] or r["other_name"])

    return {
        "items": [
            {
                "id": r["id"],
                "entry_id": r["entry_id"],
                "account_id": r["account_id"],
                "at": r["effective_at"].isoformat(),
                "name": who(r),
                "note": r["memo"],
                "amount": r["amount"],
                "balance": r["balance"],
                "hold": r["hold"],
            }
            for r in page
        ],
        "next_cursor": encode_cursor(page[-1]["effective_at"], page[-1]["id"])
        if len(rows) > limit
        else None,
    }
