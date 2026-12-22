"""Load an IBM AML CSV into its own database and record how long it took.

Usage:  uv run python -m bench.ingest data/raw/HI-Small_Trans.csv --fresh --rowwise 20000
Results go to results/bench/ingest-<timestamp>.json.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import asyncpg
from alembic import command
from alembic.config import Config

from bench import meta
from ledgerline.db import create_pool
from ledgerline.ingest.aml import ingest
from ledgerline.ledger.consistency import find_violations
from ledgerline.ledger.service import Leg, post_entry

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "bench"
ADMIN_URL = os.environ.get(
    "LEDGERLINE_MIGRATION_URL", "postgresql://postgres:postgres@localhost:55432/ledgerline"
)
WRITER = ("ledger_api", "ledger_api")
JSON_SAFE = 2**53


def url(database: str, user: tuple[str, str] | None = None) -> str:
    parts = urlsplit(ADMIN_URL)
    netloc = parts.netloc
    if user:
        netloc = f"{user[0]}:{user[1]}@{netloc.rsplit('@', 1)[1]}"
    return urlunsplit((parts.scheme, netloc, f"/{database}", "", ""))


async def recreate(database: str) -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{database}"')
    finally:
        await conn.close()


def migrate(database: str, revision: str = "head") -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url(database))
    command.upgrade(cfg, revision)


async def set_triggers(database: str, *, enabled: bool) -> None:
    # Measurement only: shows what the commit-time balance check costs during bulk load.
    conn = await asyncpg.connect(url(database))
    verb = "ENABLE" if enabled else "DISABLE"
    try:
        await conn.execute(f"ALTER TABLE ledger.postings {verb} TRIGGER postings_balanced")
        await conn.execute(f"ALTER TABLE ledger.journal_entries {verb} TRIGGER entries_balanced")
    finally:
        await conn.close()


async def stats(admin: asyncpg.Connection) -> dict[str, Any]:
    q = admin.fetchval
    return {
        "accounts": await q("SELECT count(*) FROM ledger.accounts"),
        "entries": await q("SELECT count(*) FROM ledger.journal_entries"),
        "postings": await q("SELECT count(*) FROM ledger.postings"),
        "partitions": await q(
            "SELECT count(*) FROM pg_inherits WHERE inhparent = 'ledger.postings'::regclass"
        ),
        "postings_in_default_partition": await q("SELECT count(*) FROM ledger.postings_default"),
        "max_abs_posting": int(await q("SELECT max(abs(amount)) FROM ledger.postings")),
        "max_abs_balance": int(await q("SELECT max(abs(balance)) FROM ledger.account_balances")),
        "database_bytes": await q("SELECT pg_database_size(current_database())"),
        "postings_bytes": await q(
            "SELECT sum(pg_total_relation_size(inhrelid))::bigint FROM pg_inherits"
            " WHERE inhparent = 'ledger.postings'::regclass"
        ),
    }


async def rowwise(path: Path, database: str, n: int) -> dict[str, Any]:
    """The obvious approach: one API-style transaction per source row."""
    await recreate(database)
    migrate(database)
    pool = await create_pool(url(database, WRITER), 1, 1)
    try:
        conn = await pool.acquire()
        await ingest(conn, path, until="transactions")
        fx = {r["code"].strip(): r["fx_id"] for r in await conn.fetch("SELECT * FROM aml_internal")}
        rows = await conn.fetch("SELECT * FROM aml_typed ORDER BY seq LIMIT $1", n)
        start = time.perf_counter()
        for r in rows:
            pay, recv = r["pay_code"], r["recv_code"]
            legs = [
                Leg(r["from_id"], r["paid_minor"], pay),
                Leg(r["to_id"], -r["recv_minor"], recv),
            ]
            if pay != recv:
                legs += [Leg(fx[pay], -r["paid_minor"], pay), Leg(fx[recv], r["recv_minor"], recv)]
            async with conn.transaction():
                await post_entry(
                    conn, legs=legs, memo=None, effective_at=r["effective_at"], action="ingest_row"
                )
        seconds = time.perf_counter() - start
        violations = await find_violations(conn)
        await pool.release(conn)
    finally:
        await pool.close()
    return {
        "rows": len(rows),
        "seconds": round(seconds, 3),
        "rows_per_s": round(len(rows) / seconds, 1),
        "invariant_violations": sum(len(v) for v in violations.values()),
    }


async def main(args: argparse.Namespace) -> int:
    git = meta.git()
    if git["dirty"] and not args.allow_dirty:
        print("working tree is dirty; commit first or pass --allow-dirty", file=sys.stderr)
        return 2
    started = meta.now()
    if args.fresh:
        await recreate(args.database)
    migrate(args.database, args.revision)
    if args.no_triggers:
        await set_triggers(args.database, enabled=False)

    pool = await create_pool(url(args.database, WRITER), 1, 1)
    try:
        async with pool.acquire() as conn:
            res = await ingest(
                conn,
                args.csv,
                chunk_rows=args.chunk_rows,
                max_chunks=args.max_chunks,
                progress=lambda m: print(m, flush=True),
            )
    finally:
        await pool.close()
        if args.no_triggers:
            await set_triggers(args.database, enabled=True)
    print(f"ingest: {res}", flush=True)

    admin = await asyncpg.connect(url(args.database))
    try:
        t = time.perf_counter()
        await admin.execute("VACUUM (ANALYZE) ledger.postings, ledger.journal_entries")
        vacuum_s = round(time.perf_counter() - t, 1)
        t = time.perf_counter()
        violations = await find_violations(admin)
        check_s = round(time.perf_counter() - t, 1)
        counts = await stats(admin)
        pg = await meta.postgres(admin)
    finally:
        await admin.close()

    set_based_s = res.seconds.get("transactions", 0.0)
    result: dict[str, Any] = {
        "benchmark": "ingest",
        "schema_version": 1,
        "started_at": started,
        "finished_at": meta.now(),
        "git": git,
        "machine": meta.machine(),
        "postgres": pg,
        "params": {
            "csv": args.csv.name,
            "sha256": res.sha256,
            "database": args.database,
            "chunk_rows": args.chunk_rows,
            "fresh": args.fresh,
            "max_chunks": args.max_chunks,
            "balance_trigger": not args.no_triggers,
            "schema_revision": args.revision,
        },
        "ingest": {
            **{k: v for k, v in vars(res).items() if k != "seconds"},
            "seconds": res.seconds,
            "transactions_rows_per_s": round(res.entries / set_based_s, 1) if set_based_s else None,
        },
        "after": {
            "vacuum_analyze_s": vacuum_s,
            "consistency_check_s": check_s,
            "invariant_violations": {k: len(v) for k, v in violations.items()},
            **counts,
            "json_safe": counts["max_abs_balance"] < JSON_SAFE,
        },
    }
    if args.rowwise:
        print(f"row-by-row baseline over {args.rowwise} rows", flush=True)
        result["rowwise"] = await rowwise(args.csv, f"{args.database}_rowwise", args.rowwise)

    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"ingest-{started.replace(':', '').replace('+0000', 'Z')}.json"
    out.write_text(json.dumps(result, indent=2, default=str) + "\n")
    print(json.dumps({k: result[k] for k in ("ingest", "after")}, indent=2, default=str))
    if "rowwise" in result:
        print(json.dumps(result["rowwise"], indent=2))
    print(f"wrote {out}")
    return 1 if violations else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("csv", type=Path)
    p.add_argument("--database", default="ledgerline_aml")
    p.add_argument("--chunk-rows", type=int, default=100_000)
    p.add_argument("--fresh", action="store_true", help="drop and recreate the database first")
    p.add_argument("--rowwise", type=int, default=0, help="also time N rows posted one by one")
    p.add_argument("--revision", default="head", help="schema revision, to compare triggers")
    p.add_argument("--max-chunks", type=int, default=None, help="stop early (for comparisons)")
    p.add_argument("--no-triggers", action="store_true", help="balance trigger off (measurement)")
    p.add_argument("--allow-dirty", action="store_true")
    return p.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
