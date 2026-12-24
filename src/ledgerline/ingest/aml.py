"""Bulk-load an IBM AML transactions CSV into the ledger.

COPY into a temp table, validate everything, then set-based inserts in chunks.
Each chunk is one transaction, so the deferred balance trigger checks every entry.
A file is identified by its SHA-256: reloading it is a no-op, and a stopped load resumes.
"""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ledgerline.db import Conn

# IBM AML currency names -> ledger currency codes.
CURRENCY_CODES = {
    "Australian Dollar": "AUD",
    "Bitcoin": "BTC",
    "Brazil Real": "BRL",
    "Canadian Dollar": "CAD",
    "Euro": "EUR",
    "Mexican Peso": "MXN",
    "Ruble": "RUB",
    "Rupee": "INR",
    "Saudi Riyal": "SAR",
    "Shekel": "ILS",
    "Swiss Franc": "CHF",
    "UK Pound": "GBP",
    "US Dollar": "USD",
    "Yen": "JPY",
    "Yuan": "CNY",
}
COLUMNS = [
    "ts",
    "from_bank",
    "from_account",
    "to_bank",
    "to_account",
    "amount_received",
    "receiving_currency",
    "amount_paid",
    "payment_currency",
    "payment_format",
    "is_laundering",
]
ACTOR = "ingest"
Stage = Literal["accounts", "opening", "transactions", "done"]


class IngestError(Exception):
    pass


@dataclass
class IngestResult:
    file_id: int
    sha256: str
    rows: int
    skipped: bool = False
    accounts_created: int = 0
    partitions_created: int = 0
    opening_entries: int = 0
    entries: int = 0
    chunks: int = 0
    seconds: dict[str, float] = field(default_factory=dict)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def external_ref(bank: str, account: str, currency: str) -> str:
    # IBM accounts can hold several currencies; the ledger gets one account per currency.
    return f"{bank}:{account}:{currency}"


_RAW = f"""
    CREATE TEMP TABLE aml_raw (
      source_row bigint GENERATED ALWAYS AS IDENTITY,
      {", ".join(f"{c} text" for c in COLUMNS)}
    )
"""

_VIEW = """
    CREATE TEMP VIEW aml_v AS
    SELECT r.source_row,
           r.ts::timestamp AT TIME ZONE 'UTC' AS effective_at,
           r.from_bank || ':' || r.from_account || ':' || pc.code AS from_ref,
           r.to_bank || ':' || r.to_account || ':' || rc.code AS to_ref,
           pc.code AS pay_code, rc.code AS recv_code,
           (r.amount_paid::numeric * 10::numeric ^ pc.exponent)::bigint AS paid_minor,
           (r.amount_received::numeric * 10::numeric ^ rc.exponent)::bigint AS recv_minor,
           r.payment_format, r.is_laundering = '1' AS is_laundering
    FROM aml_raw r
    JOIN aml_currency pc ON pc.name = r.payment_currency
    JOIN aml_currency rc ON rc.name = r.receiving_currency
"""

# One pass: every rule that would make a row unloadable, with the first offending row.
_NUM = r"'^[0-9]+(\.[0-9]+)?$'"
_ID = r"'^[0-9A-Za-z]+$'"
_NUMS_OK = f"r.amount_paid ~ {_NUM} AND r.amount_received ~ {_NUM}"
_ALL_OK = f"{_NUMS_OK} AND pc.name IS NOT NULL AND rc.name IS NOT NULL"
_CHECKS = {
    "unknown_currency": "pc.name IS NULL OR rc.name IS NULL",
    "bad_timestamp": r"r.ts !~ '^\d{4}/\d{2}/\d{2} \d{2}:\d{2}$'",
    "bad_account": f"NOT (r.from_bank ~ {_ID} AND r.from_account ~ {_ID}"
    f" AND r.to_bank ~ {_ID} AND r.to_account ~ {_ID})",
    "bad_label": "r.is_laundering NOT IN ('0', '1')",
    "bad_amount": f"CASE WHEN {_NUMS_OK} THEN r.amount_paid::numeric = 0"
    " OR r.amount_received::numeric = 0 ELSE true END",
    # More decimals than the currency's minor unit would need rounding: refuse instead.
    "too_precise": f"CASE WHEN {_ALL_OK} THEN"
    " scale(trim_scale(r.amount_paid::numeric)) > pc.exponent"
    " OR scale(trim_scale(r.amount_received::numeric)) > rc.exponent ELSE false END",
    # Keeps every posting amount exact in JSON clients.
    "too_large": f"CASE WHEN {_ALL_OK} THEN"
    " r.amount_paid::numeric * 10::numeric ^ pc.exponent >= 2::numeric ^ 53"
    " OR r.amount_received::numeric * 10::numeric ^ rc.exponent >= 2::numeric ^ 53 ELSE false END",
    "same_currency_amounts_differ": f"CASE WHEN {_ALL_OK} THEN pc.code = rc.code"
    " AND r.amount_paid::numeric <> r.amount_received::numeric ELSE false END",
}


def _validation_sql() -> str:
    cols = [
        f"count(*) FILTER (WHERE {cond}) AS {name},"
        f" min(r.source_row) FILTER (WHERE {cond}) AS {name}_first"
        for name, cond in _CHECKS.items()
    ]
    # Built from module constants only, no input.
    return f"""
        SELECT {", ".join(cols)}
        FROM aml_raw r
        LEFT JOIN aml_currency pc ON pc.name = r.payment_currency
        LEFT JOIN aml_currency rc ON rc.name = r.receiving_currency
    """  # noqa: S608


async def _stage_file(conn: Conn, path: Path) -> int:
    await conn.execute("DROP VIEW IF EXISTS aml_v")
    await conn.execute(
        "DROP TABLE IF EXISTS aml_raw, aml_currency, aml_typed, aml_internal, aml_chunk, aml_deltas"
    )
    await conn.execute(_RAW)
    await conn.copy_to_table(
        "aml_raw", source=path, columns=COLUMNS, format="csv", header=True, schema_name="pg_temp"
    )
    await conn.execute(
        "CREATE TEMP TABLE aml_currency (name text PRIMARY KEY, code text, exponent int)"
    )
    await conn.execute(
        """
        INSERT INTO aml_currency
        SELECT t.name, c.code, c.exponent
        FROM unnest($1::text[], $2::text[]) AS t(name, code)
        JOIN ledger.currencies c ON c.code = t.code
        """,
        list(CURRENCY_CODES),
        list(CURRENCY_CODES.values()),
    )
    row = await conn.fetchrow(_validation_sql())
    assert row is not None
    problems = [f"{n}: {row[n]} rows, first at row {row[n + '_first']}" for n in _CHECKS if row[n]]
    if problems:
        raise IngestError("file rejected, nothing loaded; " + "; ".join(problems))
    if not await conn.fetchval("SELECT EXISTS (SELECT 1 FROM aml_raw)"):
        raise IngestError("file has no rows")
    await conn.execute(_VIEW)
    return int(await conn.fetchval("SELECT count(*) FROM aml_raw"))


async def _file_row(conn: Conn, sha: str, name: str, rows: int) -> tuple[int, Stage, int]:
    await conn.execute(
        "INSERT INTO ingest.files (sha256, name, rows) VALUES ($1, $2, $3)"
        " ON CONFLICT (sha256) DO NOTHING",
        sha,
        name,
        rows,
    )
    row = await conn.fetchrow(
        "SELECT id, stage, rows_done FROM ingest.files WHERE sha256 = $1", sha
    )
    assert row is not None
    return int(row["id"]), row["stage"], int(row["rows_done"])


async def _advance(conn: Conn, file_id: int, stage: Stage, rows_done: int | None = None) -> None:
    await conn.execute(
        "UPDATE ingest.files SET stage = $2, rows_done = coalesce($3, rows_done),"
        " updated_at = now() WHERE id = $1",
        file_id,
        stage,
        rows_done,
    )


async def _audit(conn: Conn, action: str, file_id: int, payload: dict[str, object]) -> None:
    await conn.execute(
        "INSERT INTO ledger.audit_log (actor, action, target, payload) VALUES ($1, $2, $3, $4)",
        ACTOR,
        action,
        f"ingest_file:{file_id}",
        payload,
    )


async def _create_accounts(conn: Conn, file_id: int) -> int:
    async with conn.transaction():
        created = await conn.fetchval(
            """
            WITH refs AS (
              SELECT from_ref AS ref, pay_code AS code, false AS internal FROM aml_v
              UNION SELECT to_ref, recv_code, false FROM aml_v
              UNION SELECT 'aml:' || k || ':' || code, code, true
                    FROM (SELECT DISTINCT code FROM aml_v, LATERAL (VALUES (pay_code), (recv_code))
                          AS c(code)) cs, (VALUES ('opening'), ('fx')) AS kinds(k)
            ), new AS (
              INSERT INTO ledger.accounts (external_ref, type, currency, allow_negative)
              SELECT ref,
                     (CASE WHEN internal THEN 'equity' ELSE 'liability' END)::ledger.account_type,
                     code, internal
              FROM refs ORDER BY ref
              ON CONFLICT (external_ref) DO NOTHING
              RETURNING id
            ), bal AS (
              INSERT INTO ledger.account_balances (account_id, balance, updated_at)
              SELECT id, 0, now() FROM new
            )
            SELECT count(*) FROM new
            """
        )
        await _audit(conn, "ingest_accounts", file_id, {"accounts_created": int(created)})
        await _advance(conn, file_id, "opening")
    return int(created)


async def _build_typed(conn: Conn) -> tuple[int, int]:
    """Resolve account ids and number rows in posting order: (time, file row)."""
    await conn.execute(
        """
        CREATE TEMP TABLE aml_typed AS
        SELECT row_number() OVER (ORDER BY v.effective_at, v.source_row) AS seq,
               v.source_row, v.effective_at, fa.id AS from_id, ta.id AS to_id,
               v.pay_code, v.recv_code, v.paid_minor, v.recv_minor,
               v.payment_format, v.is_laundering
        FROM aml_v v
        JOIN ledger.accounts fa ON fa.external_ref = v.from_ref
        JOIN ledger.accounts ta ON ta.external_ref = v.to_ref
        """
    )
    await conn.execute("CREATE UNIQUE INDEX ON aml_typed (seq)")
    # Per-transaction scratch tables, emptied at every commit.
    await conn.execute(
        "CREATE TEMP TABLE aml_chunk ON COMMIT DELETE ROWS AS"
        " SELECT 0::bigint AS entry_id, * FROM aml_typed WITH NO DATA"
    )
    await conn.execute(
        "CREATE TEMP TABLE aml_deltas (account_id bigint PRIMARY KEY, delta bigint NOT NULL)"
        " ON COMMIT DELETE ROWS"
    )
    await conn.execute("ANALYZE aml_typed")
    await conn.execute(
        """
        CREATE TEMP TABLE aml_internal AS
        SELECT c.code,
               (SELECT id FROM ledger.accounts WHERE external_ref = 'aml:fx:' || c.code) AS fx_id,
               (SELECT id FROM ledger.accounts WHERE external_ref = 'aml:opening:' || c.code)
                 AS opening_id
        FROM ledger.currencies c
        """
    )
    span = await conn.fetchrow(
        "SELECT min(effective_at)::date AS lo, max(effective_at)::date AS hi FROM aml_typed"
    )
    assert span is not None
    return int(await conn.fetchval("SELECT count(*) FROM aml_typed")), int(
        await conn.fetchval(
            "SELECT ledger.ensure_postings_partitions($1::date - 1, $2::date)",
            span["lo"],
            span["hi"],
        )
    )


async def _lock_and_apply(conn: Conn) -> None:
    """Apply deltas from temp table aml_deltas, locking rows in ascending id order."""
    await conn.execute(
        """
        SELECT 1 FROM ledger.account_balances
        WHERE account_id IN (SELECT account_id FROM aml_deltas)
        ORDER BY account_id FOR UPDATE
        """
    )
    await conn.execute(
        """
        UPDATE ledger.account_balances b
        SET balance = b.balance + d.delta, version = b.version + 1, updated_at = now()
        FROM aml_deltas d WHERE b.account_id = d.account_id AND d.delta <> 0
        """
    )


async def _open_balances(conn: Conn, file_id: int) -> int:
    """Fund each account with the least amount that keeps it >= 0 throughout the file."""
    async with conn.transaction():
        await conn.execute(
            """
            CREATE TEMP TABLE aml_opening ON COMMIT DROP AS
            WITH moves AS (
              SELECT from_id AS account_id, seq, -paid_minor AS delta FROM aml_typed
              UNION ALL SELECT to_id, seq, recv_minor FROM aml_typed
            ), running AS (
              SELECT account_id,
                     sum(delta) OVER (PARTITION BY account_id ORDER BY seq) AS bal
              FROM (SELECT account_id, seq, sum(delta) AS delta FROM moves GROUP BY 1, 2) m
            ), low AS (
              SELECT account_id, min(bal) AS low FROM running GROUP BY account_id
            )
            SELECT nextval('ledger.journal_entries_id_seq') AS entry_id, s.*
            FROM (
              -- Customer accounts are liabilities: holder balance = -raw balance.
              SELECT l.account_id, a.currency AS code, (-(l.low - b.balance))::bigint AS amount
              FROM low l
              JOIN ledger.accounts a ON a.id = l.account_id
              JOIN ledger.account_balances b ON b.account_id = l.account_id
              WHERE -b.balance + l.low < 0
              ORDER BY l.account_id
            ) s
            """
        )
        at = await conn.fetchval(
            "SELECT (min(effective_at) AT TIME ZONE 'UTC')::date - 1 FROM aml_typed"
        )
        n = int(await conn.fetchval("SELECT count(*) FROM aml_opening"))
        await conn.execute(
            """
            INSERT INTO ledger.journal_entries (id, memo, effective_at) OVERRIDING SYSTEM VALUE
            SELECT entry_id, 'opening balance', $1::date::timestamp AT TIME ZONE 'UTC'
            FROM aml_opening ORDER BY entry_id
            """,
            at,
        )
        await conn.execute(
            """
            WITH p AS (
              INSERT INTO ledger.postings (entry_id, account_id, amount, currency, effective_at)
              SELECT o.entry_id, x.account_id, x.amount, o.code,
                     $1::date::timestamp AT TIME ZONE 'UTC'
              FROM aml_opening o
              JOIN aml_internal i ON i.code = o.code,
              LATERAL (VALUES (o.account_id, -o.amount), (i.opening_id, o.amount))
                AS x(account_id, amount)
              ORDER BY o.entry_id
              RETURNING account_id, amount
            )
            INSERT INTO aml_deltas
            SELECT account_id, sum(amount)::bigint FROM p GROUP BY account_id
            """,
            at,
        )
        await _lock_and_apply(conn)
        await conn.execute(
            """
            INSERT INTO ingest.opening_balances (file_id, account_id, entry_id, amount)
            SELECT $1, account_id, entry_id, amount FROM aml_opening
            """,
            file_id,
        )
        await _audit(conn, "ingest_opening", file_id, {"entries": n})
        await _advance(conn, file_id, "transactions")
    return n


async def _load_chunk(conn: Conn, file_id: int, lo: int, hi: int, total: int) -> int:
    async with conn.transaction():
        await conn.execute(
            """
            INSERT INTO aml_chunk
            SELECT nextval('ledger.journal_entries_id_seq'), t.*
            FROM (SELECT * FROM aml_typed WHERE seq BETWEEN $1 AND $2 ORDER BY seq) t
            """,
            lo,
            hi,
        )
        await conn.execute(
            """
            INSERT INTO ledger.journal_entries (id, effective_at) OVERRIDING SYSTEM VALUE
            SELECT entry_id, effective_at FROM aml_chunk ORDER BY entry_id
            """
        )
        await conn.execute(
            """
            WITH p AS (
              INSERT INTO ledger.postings (entry_id, account_id, amount, currency, effective_at)
              SELECT c.entry_id, x.account_id, x.amount, x.code, c.effective_at
              FROM aml_chunk c
              JOIN aml_internal pi ON pi.code = c.pay_code
              JOIN aml_internal ri ON ri.code = c.recv_code,
              LATERAL (VALUES
                -- Payer is debited, payee credited (customer accounts are liabilities).
                (c.from_id, c.paid_minor, c.pay_code, true),
                (c.to_id, -c.recv_minor, c.recv_code, true),
                -- Cross-currency: each side balances in its own currency via an FX account.
                (pi.fx_id, -c.paid_minor, c.pay_code, c.pay_code <> c.recv_code),
                (ri.fx_id, c.recv_minor, c.recv_code, c.pay_code <> c.recv_code)
              ) AS x(account_id, amount, code, keep)
              WHERE x.keep
              ORDER BY c.effective_at, c.entry_id
              RETURNING account_id, amount
            )
            INSERT INTO aml_deltas
            SELECT account_id, sum(amount)::bigint FROM p GROUP BY account_id
            """
        )
        await _lock_and_apply(conn)
        n = int(
            await conn.fetchval(
                """
                WITH m AS (
                  INSERT INTO ingest.aml_transactions
                    (file_id, source_row, entry_id, payment_format, is_laundering)
                  SELECT $1, source_row, entry_id, payment_format, is_laundering FROM aml_chunk
                  RETURNING 1
                )
                SELECT count(*) FROM m
                """,
                file_id,
            )
        )
        await _audit(conn, "ingest_chunk", file_id, {"seq_from": lo, "seq_to": hi, "entries": n})
        await _advance(conn, file_id, "done" if hi >= total else "transactions", hi)
    return n


async def ingest(
    conn: Conn,
    path: Path,
    *,
    chunk_rows: int = 100_000,
    until: Stage = "done",
    max_chunks: int | None = None,
    progress: Callable[[str], None] = lambda _: None,
) -> IngestResult:
    """Load `path`. Stops before stage `until`, or after `max_chunks` chunks (for tests)."""
    clock = time.perf_counter()
    seconds: dict[str, float] = {}

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        seconds[name] = round(seconds.get(name, 0.0) + now - clock, 3)
        clock = now

    sha = sha256_file(path)
    lap("hash")
    known = await conn.fetchval("SELECT stage FROM ingest.files WHERE sha256 = $1", sha)
    if known == "done":
        file_id = await conn.fetchval("SELECT id FROM ingest.files WHERE sha256 = $1", sha)
        rows = await conn.fetchval("SELECT rows FROM ingest.files WHERE id = $1", file_id)
        # Also here, in case an earlier load finished but its refresh didn't.
        await conn.execute("SELECT agent.refresh_payments()")
        return IngestResult(int(file_id), sha, int(rows), skipped=True, seconds=seconds)

    rows = await _stage_file(conn, path)
    lap("copy_and_validate")
    file_id, stage, done = await _file_row(conn, sha, path.name, rows)
    result = IngestResult(file_id, sha, rows, seconds=seconds)
    progress(f"file {file_id}: {rows} rows staged, stage {stage}, {done} done")

    if stage == "accounts":
        if until == "accounts":
            return result
        result.accounts_created = await _create_accounts(conn, file_id)
        stage = "opening"
        lap("accounts")
    typed, result.partitions_created = await _build_typed(conn)
    if typed != rows:
        raise IngestError(f"resolved {typed} of {rows} rows to accounts")
    lap("prepare")
    if stage == "opening":
        if until == "opening":
            return result
        result.opening_entries = await _open_balances(conn, file_id)
        stage = "transactions"
        lap("opening")
    if until == "transactions":
        return result
    lo = done + 1
    while lo <= rows and (max_chunks is None or result.chunks < max_chunks):
        hi = min(lo + chunk_rows - 1, rows)
        result.entries += await _load_chunk(conn, file_id, lo, hi, rows)
        result.chunks += 1
        progress(f"rows {lo}-{hi} of {rows}")
        lo = hi + 1
    lap("transactions")
    if lo > rows:
        await conn.execute("SELECT agent.refresh_payments()")
        lap("payments_view")
    return result
