"""Question limits per visitor and overall, counted in Postgres so all processes share them."""

import ipaddress
from dataclasses import dataclass

import asyncpg

from ledgerline.ledger.errors import RequestError

MINUTE = 60
DAY = 86_400


@dataclass(frozen=True)
class Rates:
    visitor_per_minute: int = 5
    visitor_per_day: int = 50
    all_per_minute: int = 20


def visitor(host: str | None) -> str:
    """IPv6 users get a whole /64, so count the block, not the address."""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


async def count_question(pool: asyncpg.Pool, who: str, rates: Rates, kind: str = "") -> None:
    """Raises 429 over a limit. The rollback means refused questions don't count."""
    async with pool.acquire() as conn, conn.transaction():
        for bucket, seconds, limit in (
            (f"{kind}visitor:{who}", MINUTE, rates.visitor_per_minute),
            (f"{kind}visitor:{who}", DAY, rates.visitor_per_day),
            (f"{kind}all", MINUTE, rates.all_per_minute),
        ):
            row = await conn.fetchrow(
                """
                INSERT INTO ledger.question_counts AS q (bucket, seconds, window_start, hits)
                VALUES ($1, $2::int,
                  to_timestamp(floor(extract(epoch FROM now()) / $2::int) * $2::int), 1)
                ON CONFLICT (bucket, seconds, window_start) DO UPDATE SET hits = q.hits + 1
                RETURNING hits, ceil(extract(epoch FROM
                  window_start + make_interval(secs => $2::int) - now()))::int AS wait
                """,
                bucket,
                seconds,
            )
            assert row is not None
            if row["hits"] > limit:
                raise RequestError(
                    429,
                    "rate_limited",
                    "too many questions, try again later",
                    {"Retry-After": str(max(row["wait"], 1))},
                )
        # Addresses aren't kept longer than the limits need them.
        await conn.execute(
            """
            DELETE FROM ledger.question_counts WHERE (bucket, seconds, window_start) IN (
              SELECT bucket, seconds, window_start FROM ledger.question_counts
              WHERE window_start < now() - make_interval(secs => 2 * seconds)
              FOR UPDATE SKIP LOCKED)
            """
        )
