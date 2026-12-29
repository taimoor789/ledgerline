"""The public demo's database: a slice of the IBM data around a few accounts.

  uv run python -m evals.demo --cut     # write data/raw/demo.csv from the full local database
  uv run python -m evals.demo           # load that file into a new database
  uv run python -m evals.demo --practice   # an empty database for visitors' practice banks

The slice has every payment of each example account, of whoever it dealt with, and of whoever they
dealt with, plus 1 in 50 of the rest. Examples come from the dev split, never the test one. Ids
come out the same on every load, so web/data/demo.json works for any copy. A hosted database must
sort text the same way: create it with LOCALE_PROVIDER libc LOCALE 'en_US.utf8' TEMPLATE template0.
"""

import argparse
import asyncio
import json
import random
import sys
from typing import Any

import asyncpg

from bench.ingest import ROOT, migrate, recreate, url
from evals import recon
from evals.rings import START, UNTIL
from ledgerline.agent import rules
from ledgerline.agent.investigate import investigate
from ledgerline.agent.lookups import Scope
from ledgerline.bank import names
from ledgerline.db import Conn, create_pool
from ledgerline.ingest.aml import ingest
from ledgerline.recon.statements import reconcile

FULL = ROOT / "data" / "raw" / "HI-Small_Trans.csv"
SLICE = ROOT / "data" / "raw" / "demo.csv"
EXAMPLES = ROOT / "web" / "data" / "demo.json"
LAUNDERING, INNOCENT, STATEMENTS = 6, 3, 3
KEEP_ONE_IN = 50
# Busier accounts are banks and big firms. Following them would pull in everything.
TOO_BUSY = 1000

_SPREAD = """
CREATE TEMP TABLE next AS
SELECT DISTINCT CASE WHEN side THEN p.to_account_id ELSE p.from_account_id END AS id
FROM near n CROSS JOIN (VALUES (true), (false)) v (side)
CROSS JOIN LATERAL (
  (SELECT from_account_id, to_account_id FROM agent.payments
   WHERE side AND from_account_id = n.id AND occurred_at < $1)
  UNION ALL
  (SELECT from_account_id, to_account_id FROM agent.payments
   WHERE NOT side AND to_account_id = n.id AND occurred_at < $1)) p
WHERE NOT n.busy
"""
_MARK_BUSY = """
UPDATE near n SET busy = (
  SELECT count(*) FROM (
    (SELECT 1 FROM agent.payments WHERE from_account_id = n.id LIMIT $1 + 1)
    UNION ALL
    (SELECT 1 FROM agent.payments WHERE to_account_id = n.id LIMIT $1 + 1)) x) > $1
"""


def examples() -> list[dict[str, str]]:
    lines = (ROOT / "evals" / "investigations.jsonl").read_text().splitlines()
    dev = [c for c in map(json.loads, lines) if c["split"] == "dev"]
    return [
        *[c for c in dev if c["kind"] == "laundering"][:LAUNDERING],
        *[c for c in dev if c["kind"] == "innocent"][:INNOCENT],
    ]


async def account_ids(conn: asyncpg.Connection | asyncpg.Pool, refs: list[str]) -> dict[str, int]:
    rows = await conn.fetch(
        "SELECT id, external_ref FROM ledger.accounts WHERE external_ref = ANY($1::text[])", refs
    )
    return {r["external_ref"]: r["id"] for r in rows}


async def cut(source: str) -> None:
    conn = await asyncpg.connect(url(source))
    try:
        ids = await account_ids(conn, [c["account"] for c in examples()])
        await conn.execute("CREATE TEMP TABLE near (id bigint PRIMARY KEY, busy bool)")
        await conn.executemany("INSERT INTO near VALUES ($1, false)", [(i,) for i in ids.values()])
        for _ in range(2):
            await conn.execute(_SPREAD.replace("$1", f"'{UNTIL.isoformat()}'"))
            await conn.execute("INSERT INTO near SELECT id FROM next ON CONFLICT DO NOTHING")
            await conn.execute("DROP TABLE next")
            await conn.execute(_MARK_BUSY.replace("$1", str(TOO_BUSY)))
        rows = await conn.fetch(
            """
            SELECT t.source_row FROM near n JOIN agent.payments p
              ON n.id IN (p.from_account_id) AND NOT n.busy
            JOIN ingest.aml_transactions t USING (entry_id)
            UNION
            SELECT t.source_row FROM near n JOIN agent.payments p
              ON n.id IN (p.to_account_id) AND NOT n.busy
            JOIN ingest.aml_transactions t USING (entry_id)
            """
        )
    finally:
        await conn.close()
    keep = {r["source_row"] for r in rows}
    rng = random.Random(7)  # noqa: S311
    last, written = UNTIL.strftime("%Y/%m/%d"), 0
    with FULL.open() as src, SLICE.open("w") as out:
        out.write(next(src))
        for n, line in enumerate(src, 1):
            if (rng.randrange(KEEP_ONE_IN) == 0 or n in keep) and line[:10] < last:
                out.write(line)
                written += 1
    print(f"kept {len(keep)} payments around the examples; {written} in all")


async def name_accounts(conn: Conn) -> None:
    rows = await conn.fetch("SELECT DISTINCT account_number FROM agent.accounts")
    made = names.generate(r["account_number"] for r in rows)
    await conn.copy_records_to_table("holders", schema_name="bank", records=made.items())


async def review_list(database: str) -> list[dict[str, Any]]:
    """The examples the rules flag, and why, for the site's review list."""
    pool = await create_pool(url(database), 1, 2)
    try:
        ids = await account_ids(pool, [c["account"] for c in examples()])
        found = []
        for account in ids.values():
            r = await investigate(account, llm=None, pool=pool, scope=Scope(START, UNTIL))
            assert r is not None
            assert r.seed_facts is not None
            if not r.suspicious:
                continue
            me = r.seed_facts
            hubs = [f for f in r.candidates if f.direct and rules.hub(f)]
            hub = me if rules.hub(me) else max(hubs, key=lambda f: max(f.payers, f.payees))
            held = await names.of_accounts(pool, [account, hub.account_id])
            found.append(
                {
                    "account_id": account,
                    "holder": held[account],
                    "currency": me.currency,
                    "received": me.received_minor,
                    "sent": me.sent_minor,
                    # The rule looks at the busier side of the account it's about.
                    "hub": held[hub.account_id],
                    "paid_by": hub.payers if hub.payers >= hub.payees else None,
                    "paid": hub.payees if hub.payees > hub.payers else None,
                }
            )
        return sorted(found, key=lambda f: f["account_id"])
    finally:
        await pool.close()


async def load(database: str) -> list[dict[str, Any]]:
    """Fill a migrated database. Returns the example statements."""
    pool = await create_pool(url(database), 1, 1)
    try:
        async with pool.acquire() as conn:
            await conn.execute("SET ROLE ledger_writer")
            await ingest(conn, SLICE)
            await conn.execute("RESET ROLE")  # the writer can't read the agent's views
            made = []
            accounts = await recon.pick(conn, recon.SEEDS["dev"], STATEMENTS)
            for account in accounts:
                rng = random.Random(account)  # noqa: S311
                paid = await recon.payments(conn, account)
                s = recon.make(rng, paid, recon.FROM, recon.TO)
                async with conn.transaction():
                    await conn.execute("SET LOCAL ROLE ledger_writer")
                    got = await reconcile(
                        conn, account_id=account, period_from=recon.FROM, period_to=recon.TO,
                        lines=s.lines,
                    )  # fmt: skip
                made.append(
                    {
                        "statement_id": got["statement_id"],
                        "account_id": account,
                        "planted_errors": len(s.errors),
                    }
                )
            await name_accounts(conn)
            await conn.execute("ANALYZE")
            return made
    finally:
        await pool.close()


async def verdicts(database: str) -> dict[str, tuple[bool, list[str]]]:
    """The rules' answer for each example, by account name so databases can be compared."""
    pool = await create_pool(url(database, ("ledger_agent", "ledger_agent")), 1, 2)
    try:
        out = {}
        refs = [c["account"] for c in examples()]
        for ref in refs:
            bank, number, currency = ref.split(":")
            start = await pool.fetchval(
                "SELECT account_id FROM agent.accounts"
                " WHERE bank = $1 AND account_number = $2 AND currency = $3",
                bank,
                number,
                currency,
            )
            r = await investigate(start, llm=None, pool=pool, scope=Scope(START, UNTIL))
            assert r is not None
            names = {f.account_id: f"{f.name}:{f.currency}" for f in r.candidates}
            out[ref] = (r.suspicious, sorted(names[i] for i in r.ranking[:10]))
        return out
    finally:
        await pool.close()


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cut", action="store_true")
    p.add_argument("--source", default="ledgerline_aml")
    p.add_argument("--database", default="ledgerline_demo")
    p.add_argument("--practice", action="store_true", help="make a practice database and stop")
    p.add_argument("--existing", action="store_true", help="fill an empty hosted database as it is")
    args = p.parse_args()
    if args.cut:
        await cut(args.source)
        return 0
    if args.practice:
        name = "ledgerline_practice"
        await recreate(name)
        await asyncio.to_thread(migrate, name)
        return 0
    if not args.existing:
        await recreate(args.database)
    await asyncio.to_thread(migrate, args.database)
    statements = await load(args.database)
    conn = await asyncpg.connect(url(args.database))
    try:
        size = await conn.fetchval("SELECT pg_size_pretty(pg_database_size(current_database()))")
        payments = await conn.fetchval("SELECT count(*) FROM agent.payments")
        held = await names.of_accounts(conn, [s["account_id"] for s in statements])
    finally:
        await conn.close()
    found = {
        "until": UNTIL.isoformat(),
        "days": (UNTIL - START).days,
        "payments": payments,
        "cases": await review_list(args.database),
        "statements": [
            {"statement_id": s["statement_id"], "holder": held[s["account_id"]]} for s in statements
        ],
    }
    print(f"{payments} payments, {size}")
    if args.existing:
        same = json.loads(EXAMPLES.read_text()) == found
        print("matches web/data/demo.json" if same else "DIFFERS from web/data/demo.json")
        return 0 if same else 1
    EXAMPLES.parent.mkdir(parents=True, exist_ok=True)
    EXAMPLES.write_text(json.dumps(found, indent=2) + "\n")
    full, here = await verdicts(args.source), await verdicts(args.database)
    for ref, (flagged, top) in full.items():
        now, top_now = here[ref]
        print(ref, "flagged" if now else "clear", f"{len(set(top) & set(top_now))}/{len(top)} same")
        if now != flagged:
            print("  verdict differs from the full data")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
