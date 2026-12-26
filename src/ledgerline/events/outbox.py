"""Events wait in a table until the relay sends them."""

from typing import Any

from ledgerline.db import Conn

ENTRIES = "ledger.entries"


async def add(conn: Conn, topic: str, key: str, payload: dict[str, Any]) -> None:
    """Call inside the transaction that makes the change: both commit, or neither does."""
    await conn.execute(
        "INSERT INTO ledger.outbox_events (topic, key, payload) VALUES ($1, $2, $3)",
        topic,
        key,
        payload,
    )
