"""Reuses finished answers on the public demo, where the data never changes.

A repeat costs nothing and isn't counted against the visitor's limits.
"""

from typing import Any

import asyncpg


async def find(pool: asyncpg.Pool, kind: str, text: str) -> dict[str, Any] | None:
    body: dict[str, Any] | None = await pool.fetchval(
        "SELECT body FROM ledger.saved_answers WHERE kind = $1 AND input = $2", kind, text
    )
    return body


async def keep(pool: asyncpg.Pool, kind: str, text: str, body: dict[str, Any]) -> None:
    await pool.execute(
        "INSERT INTO ledger.saved_answers (kind, input, body) VALUES ($1, $2, $3)"
        " ON CONFLICT DO NOTHING",
        kind,
        text,
        body,
    )


def same_question(text: str) -> str:
    return " ".join(text.split()).casefold()
