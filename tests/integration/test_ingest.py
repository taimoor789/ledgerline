"""Bulk ingest of IBM AML files: exact amounts, balanced entries, resumable, all-or-nothing."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import asyncpg
import pytest

from ledgerline.db import Conn
from ledgerline.ingest.aml import IngestError, ingest
from ledgerline.ledger.consistency import find_violations
from tests.aml_model import Row, expect, write_csv

pytestmark = pytest.mark.db

T0 = datetime(2022, 9, 1, 0, 20, tzinfo=UTC)
D = Decimal

ROWS = [
    # Later row first: the file is not in time order.
    Row(T0 + timedelta(days=1), "010", "A1", "020", "B1", D("50.25"), "US Dollar", D("50.25"),
        "US Dollar"),
    Row(T0, "020", "B1", "010", "A1", D("100"), "US Dollar", D("100"), "US Dollar", "Wire",
        laundering=True),
    # Self-transfer.
    Row(T0, "010", "A1", "010", "A1", D("7.5"), "US Dollar", D("7.5"), "US Dollar",
        "Reinvestment"),
    # Cross-currency: A1 pays dollars, C1 receives euros.
    Row(T0 + timedelta(hours=1), "010", "A1", "030", "C1", D("9.10"), "US Dollar", D("8.37"),
        "Euro"),
    # Bitcoin keeps all six decimals; yen keeps its fractional part.
    Row(T0 + timedelta(hours=2), "040", "W1", "040", "W2", D("0.000123"), "Bitcoin",
        D("0.000123"), "Bitcoin", "Bitcoin"),
    Row(T0 + timedelta(hours=3), "050", "Y1", "050", "Y2", D("1234.56"), "Yen", D("1234.56"),
        "Yen"),
    # A1 also holds euros: a second ledger account.
    Row(T0 + timedelta(hours=4), "030", "C1", "010", "A1", D("1.00"), "Euro", D("1.00"), "Euro"),
]  # fmt: skip


@pytest.fixture
async def conn(pool: asyncpg.Pool, clean: None) -> AsyncIterator[Conn]:
    async with pool.acquire() as c:
        yield c


async def holder_balances(conn: Conn) -> dict[str, int]:
    rows = await conn.fetch(
        """
        SELECT a.external_ref, -b.balance AS balance
        FROM ledger.accounts a JOIN ledger.account_balances b ON b.account_id = a.id
        WHERE a.type = 'liability'
        """
    )
    return {r["external_ref"]: r["balance"] for r in rows}


async def test_ingest_matches_row_by_row_model(conn: Conn, tmp_path: Path) -> None:
    path = write_csv(tmp_path / "t.csv", ROWS)
    exp = expect(ROWS)

    res = await ingest(conn, path, chunk_rows=3)

    assert (res.rows, res.entries, res.chunks) == (7, 7, 3)
    assert res.opening_entries == len(exp.openings)
    assert await holder_balances(conn) == exp.balances
    assert await find_violations(conn) == {}
    openings = await conn.fetch(
        "SELECT a.external_ref, o.amount FROM ingest.opening_balances o"
        " JOIN ledger.accounts a ON a.id = o.account_id"
    )
    assert {r["external_ref"]: r["amount"] for r in openings} == exp.openings
    # Two postings per row, plus two FX legs per cross-currency row, plus two per opening.
    postings = await conn.fetchval("SELECT count(*) FROM ledger.postings")
    assert postings == 2 * len(ROWS) + 2 * exp.fx_rows + 2 * len(exp.openings)
    assert (
        await conn.fetchval(
            "SELECT amount FROM ledger.postings p JOIN ledger.accounts a ON a.id = p.account_id"
            " WHERE a.external_ref = '040:W2:BTC'"
        )
        == -12_300
    )  # 0.000123 BTC in satoshis, credited to the payee


async def test_labels_and_formats_stay_in_the_ingest_schema(conn: Conn, tmp_path: Path) -> None:
    await ingest(conn, write_csv(tmp_path / "t.csv", ROWS))
    rows = await conn.fetch(
        "SELECT source_row, payment_format, is_laundering FROM ingest.aml_transactions"
        " ORDER BY source_row"
    )
    assert [r["is_laundering"] for r in rows] == [r.laundering for r in ROWS]
    assert [r["payment_format"] for r in rows] == [r.payment_format for r in ROWS]


async def test_entries_follow_time_order(conn: Conn, tmp_path: Path) -> None:
    await ingest(conn, write_csv(tmp_path / "t.csv", ROWS))
    times = await conn.fetch(
        "SELECT e.effective_at FROM ingest.aml_transactions t"
        " JOIN ledger.journal_entries e ON e.id = t.entry_id ORDER BY e.id"
    )
    assert [r[0] for r in times] == sorted(r[0] for r in times)


async def test_postings_land_in_daily_partitions(conn: Conn, tmp_path: Path) -> None:
    res = await ingest(conn, write_csv(tmp_path / "t.csv", ROWS))
    assert res.partitions_created >= 0
    parts = await conn.fetch(
        "SELECT tableoid::regclass::text AS part, count(*) FROM ledger.postings GROUP BY 1"
    )
    names = {r["part"] for r in parts}
    # Openings sit on the day before the first transaction.
    assert names <= {
        "ledger.postings_20220831",
        "ledger.postings_20220901",
        "ledger.postings_20220902",
    }
    assert "ledger.postings_default" not in names


async def test_reloading_a_file_is_a_noop(conn: Conn, tmp_path: Path) -> None:
    path = write_csv(tmp_path / "t.csv", ROWS)
    await ingest(conn, path)
    before = await conn.fetchval("SELECT count(*) FROM ledger.postings")

    again = await ingest(conn, path)

    assert again.skipped
    assert await conn.fetchval("SELECT count(*) FROM ledger.postings") == before


async def test_a_stopped_load_resumes_where_it_stopped(
    pool: asyncpg.Pool, conn: Conn, tmp_path: Path
) -> None:
    path = write_csv(tmp_path / "t.csv", ROWS)
    first = await ingest(conn, path, chunk_rows=2, max_chunks=2)
    assert first.entries == 4

    async with pool.acquire() as other:
        rest = await ingest(other, path, chunk_rows=2)

    assert (rest.opening_entries, rest.accounts_created, rest.entries) == (0, 0, 3)
    assert await holder_balances(conn) == expect(ROWS).balances
    assert await conn.fetchval("SELECT stage FROM ingest.files") == "done"
    assert await find_violations(conn) == {}


def bad(**change: object) -> Row:
    base = {"ts": T0, "from_bank": "1", "from_account": "A", "to_bank": "2", "to_account": "B",
            "paid": D("1"), "pay_currency": "US Dollar", "received": D("1"),
            "recv_currency": "US Dollar"}  # fmt: skip
    return Row(**(base | change))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (bad(paid=D("1.005"), received=D("1.005")), "too_precise"),
        (bad(paid=D("0"), received=D("0")), "bad_amount"),
        (bad(received=D("2")), "same_currency_amounts_differ"),
        (bad(paid=D("100000000000000"), received=D("100000000000000")), "too_large"),
        (bad(from_account="A:B"), "bad_account"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
async def test_a_bad_row_rejects_the_whole_file(
    conn: Conn, tmp_path: Path, row: Row, problem: str
) -> None:
    path = write_csv(tmp_path / "t.csv", [ROWS[0], row])
    with pytest.raises(IngestError, match=f"{problem}: 1 rows, first at row 2"):
        await ingest(conn, path)
    assert await conn.fetchval("SELECT count(*) FROM ledger.accounts") == 0
    assert await conn.fetchval("SELECT count(*) FROM ingest.files") == 0


@pytest.mark.parametrize(
    ("column", "value", "problem"),
    [(6, "Doubloon", "unknown_currency"), (0, "2022-09-01", "bad_timestamp"),
     (10, "yes", "bad_label"), (7, "1e3", "bad_amount")],
)  # fmt: skip
async def test_malformed_fields_are_rejected(
    conn: Conn, tmp_path: Path, column: int, value: str, problem: str
) -> None:
    path = write_csv(tmp_path / "t.csv", [ROWS[0]])
    lines = path.read_text().splitlines()
    fields = lines[1].split(",")
    fields[column] = value
    path.write_text("\n".join([lines[0], ",".join(fields)]) + "\n")
    with pytest.raises(IngestError, match=problem):
        await ingest(conn, path)


async def test_an_empty_file_is_rejected(conn: Conn, tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="no rows"):
        await ingest(conn, write_csv(tmp_path / "t.csv", []))
