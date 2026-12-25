"""Matches a bank statement to the ledger, strictest pass first.

Each pass only sees what earlier ones left. Within a pass, a line and an entry pair up only when
each is the other's best option (closest amount, then oldest), repeated until nothing more pairs.
Every line, and every entry in
the period, ends up in exactly one result.
"""

from dataclasses import dataclass

from ledgerline.db import Conn

SETTLE_DAYS = 2  # a payment normally reaches the bank within this many days
SHIFT_DAYS = 10  # after that it's late; beyond this it isn't treated as the same payment
DUPLICATE_DAYS = 3

# One row per entry, seen from this account. Entries that net to zero here never reach the bank.
_ENTRIES = """
    CREATE TEMP TABLE recon_e ON COMMIT DROP AS
    WITH mine AS (
      SELECT p.entry_id, p.effective_at,
             sum(CASE WHEN a.type IN ('asset', 'expense') THEN p.amount ELSE -p.amount END)::bigint
               AS amount
      FROM ledger.postings p JOIN ledger.accounts a ON a.id = p.account_id
      WHERE p.account_id = $1
        AND p.effective_at >= ($2::date - $4::int)::timestamp AT TIME ZONE 'UTC'
        AND p.effective_at < ($3::date + 1)::timestamp AT TIME ZONE 'UTC'
      GROUP BY 1, 2
      HAVING sum(p.amount) <> 0
    )
    SELECT m.entry_id, m.amount, (m.effective_at AT TIME ZONE 'UTC')::date AS day, o.party,
           row_number() OVER (PARTITION BY m.amount, o.party,
                                (m.effective_at AT TIME ZONE 'UTC')::date
                              ORDER BY m.entry_id) AS k,
           (SELECT string_agg(c, '' ORDER BY c)
            FROM regexp_split_to_table(abs(m.amount)::text, '') c) AS digits,
           false AS done
    FROM mine m
    LEFT JOIN LATERAL (
      SELECT CASE WHEN count(DISTINCT a.id) = 1 THEN min(
               CASE WHEN a.external_ref LIKE '%:%:%'
                    THEN split_part(a.external_ref, ':', 1) || '-'
                         || split_part(a.external_ref, ':', 2)
                    ELSE a.external_ref END) END AS party
      FROM ledger.postings p JOIN ledger.accounts a ON a.id = p.account_id
      WHERE p.entry_id = m.entry_id AND p.effective_at = m.effective_at
        AND p.account_id <> $1 AND a.type <> 'equity'
    ) o ON true
    -- Settled on an earlier statement.
    WHERE NOT EXISTS (SELECT 1 FROM ledger.recon_results r
                      WHERE r.entry_id = m.entry_id AND r.line_id IS NOT NULL)
"""

# Banks print the other account as "A/C <number>", or "A/C ..<last digits>", or not at all.
_LINES = r"""
    CREATE TEMP TABLE recon_l ON COMMIT DROP AS
    SELECT id AS line_id, amount, posted_on AS day, party, tail,
           row_number() OVER (PARTITION BY amount, party, tail, posted_on ORDER BY line_no) AS k,
           (SELECT string_agg(c, '' ORDER BY c)
            FROM regexp_split_to_table(abs(amount)::text, '') c) AS digits,
           false AS done
    FROM (
      SELECT *, substring(description FROM 'A/C (?!\.\.)(.+)$') AS party,
             substring(description FROM 'A/C \.\.(.+)$') AS tail
      FROM ledger.bank_statement_lines WHERE statement_id = $1
    ) x
"""

_NAMED = "(l.party = e.party OR right(e.party, length(l.tail)) = l.tail)"
_NAMELESS = "l.party IS NULL AND l.tail IS NULL"
_SAME = "l.amount = e.amount"
_SAME_WAY = "sign(l.amount) = sign(e.amount)"
# With no name to go on, the amount must look like a slip: digits swapped, a decimal point moved
# one place, or up to 5% taken off as a fee.
_SLIP = """(l.digits = e.digits
  OR l.amount = e.amount::numeric * 10 OR e.amount = l.amount::numeric * 10
  OR abs(e.amount) - abs(l.amount) BETWEEN 1 AND abs(e.amount) / 20)"""


@dataclass(frozen=True)
class Pair:
    """Pair lines with entries when `when` holds and the bank is this many days behind."""

    status: str
    when: str
    first_day: int
    last_day: int


class Settle:
    """Moves each gap in a run of identical payments to where the delays are shortest."""


class Duplicates:
    """The same payment printed again just after a line that already found its entry."""


Pass = Pair | Settle | Duplicates

EXACT: tuple[Pass, ...] = (
    Pair("matched", f"{_SAME} AND {_NAMED}", 0, SETTLE_DAYS),
    Settle(),
    Pair("matched", f"{_SAME} AND {_NAMELESS}", 0, SETTLE_DAYS),
    Settle(),
)
# A late payment also leaves an entry over, so it goes before duplicates, which don't.
PASSES: tuple[Pass, ...] = (
    *EXACT,
    Pair("date_shifted", f"{_SAME} AND {_NAMED}", 1, SHIFT_DAYS),
    Pair("date_shifted", f"{_SAME} AND {_NAMELESS}", 1, SHIFT_DAYS),
    Duplicates(),
    Pair("amount_off", f"{_SAME_WAY} AND {_NAMED}", 0, SETTLE_DAYS),
    Pair("amount_off", f"{_SAME_WAY} AND {_NAMELESS} AND {_SLIP}", 0, SETTLE_DAYS),
    Pair("date_shifted", f"{_SAME} AND {_NAMED}", -SHIFT_DAYS, -1),
)


def _pair_sql(p: Pair) -> str:
    # Built from the constants above only, no input.
    return f"""
        WITH options AS (
          SELECT l.line_id, e.entry_id, l.day AS l_day, e.day AS e_day, l.day - e.day AS late,
                 l.amount - e.amount AS diff, abs(l.k - e.k) AS dk
          FROM recon_l l JOIN recon_e e ON {p.when}
            AND l.day - e.day BETWEEN {p.first_day} AND {p.last_day}
          WHERE NOT l.done AND NOT e.done
        ), ranked AS (
          SELECT *,
            row_number() OVER (PARTITION BY line_id ORDER BY abs(diff), e_day, dk, entry_id)
              AS for_line,
            row_number() OVER (PARTITION BY entry_id ORDER BY abs(diff), l_day, dk, line_id)
              AS for_entry
          FROM options
        ), made AS (
          INSERT INTO recon_r (line_id, entry_id, status, days_late, difference)
          SELECT line_id, entry_id, '{p.status}', late, diff
          FROM ranked WHERE for_line = 1 AND for_entry = 1
          RETURNING line_id, entry_id
        ), a AS (
          UPDATE recon_l l SET done = true FROM made WHERE made.line_id = l.line_id
        ), b AS (
          UPDATE recon_e e SET done = true FROM made WHERE made.entry_id = e.entry_id
        )
        SELECT count(*) FROM made
    """  # noqa: S608


# Oldest first leaves the fewest unmatched, but if Wednesday's payment of a daily run is missing,
# everything after it shifts by one and the last day looks missing instead. So hand a line to an
# unmatched twin entry that is closer, or an entry to a closer twin line. Each move shortens the
# total delay, so this ends.
_MOVE_ENTRY = """
    WITH found AS (
      SELECT r.line_id, r.entry_id AS old, u.entry_id AS new, l.day - u.day AS late
      FROM recon_e u
      JOIN recon_e e ON e.amount = u.amount AND e.party IS NOT DISTINCT FROM u.party AND e.done
      JOIN recon_r r ON r.entry_id = e.entry_id AND r.status = 'matched'
      JOIN recon_l l ON l.line_id = r.line_id
      WHERE NOT u.done AND l.day - u.day >= 0 AND l.day - u.day < r.days_late
      ORDER BY l.day - u.day, u.entry_id, r.line_id LIMIT 1
    ), moved AS (
      UPDATE recon_r r SET entry_id = f.new, days_late = f.late
      FROM found f WHERE r.line_id = f.line_id
    ), a AS (
      UPDATE recon_e e SET done = (e.entry_id = f.new) FROM found f
      WHERE e.entry_id IN (f.old, f.new)
    )
    SELECT count(*) FROM found
"""
_MOVE_LINE = """
    WITH found AS (
      SELECT r.entry_id, r.line_id AS old, u.line_id AS new, u.day - e.day AS late
      FROM recon_l u
      JOIN recon_l l ON l.amount = u.amount AND l.party IS NOT DISTINCT FROM u.party
        AND l.tail IS NOT DISTINCT FROM u.tail AND l.done
      JOIN recon_r r ON r.line_id = l.line_id AND r.status = 'matched'
      JOIN recon_e e ON e.entry_id = r.entry_id
      WHERE NOT u.done AND u.day - e.day >= 0 AND u.day - e.day < r.days_late
      ORDER BY u.day - e.day, u.line_id, r.entry_id LIMIT 1
    ), moved AS (
      UPDATE recon_r r SET line_id = f.new, days_late = f.late
      FROM found f WHERE r.entry_id = f.entry_id
    ), a AS (
      UPDATE recon_l l SET done = (l.line_id = f.new) FROM found f
      WHERE l.line_id IN (f.old, f.new)
    )
    SELECT count(*) FROM found
"""

_DUPLICATES = """
    WITH made AS (
      INSERT INTO recon_r (line_id, duplicate_of, status)
      SELECT DISTINCT ON (l.line_id) l.line_id, f.line_id, 'duplicated'
      FROM recon_l l
      JOIN recon_l f ON f.done AND f.amount = l.amount
        AND f.party IS NOT DISTINCT FROM l.party AND f.tail IS NOT DISTINCT FROM l.tail
        AND l.day - f.day BETWEEN 0 AND $1::int
      WHERE NOT l.done
      ORDER BY l.line_id, l.day - f.day, f.line_id
      RETURNING line_id
    )
    UPDATE recon_l l SET done = true FROM made WHERE made.line_id = l.line_id
"""

_LEFT_LINES = """
    INSERT INTO recon_r (line_id, status)
    SELECT l.line_id,
           CASE WHEN coalesce(l.party, l.tail) IS NOT NULL AND NOT EXISTS (
             SELECT 1 FROM ledger.accounts a
             WHERE l.party = a.external_ref
                OR l.party = split_part(a.external_ref, ':', 1) || '-'
                             || split_part(a.external_ref, ':', 2)
                OR right(CASE WHEN a.external_ref LIKE '%:%:%'
                              THEN split_part(a.external_ref, ':', 2)
                              ELSE a.external_ref END, length(l.tail)) = l.tail
           ) THEN 'unknown_party' ELSE 'unexplained' END
    FROM recon_l l WHERE NOT l.done
"""

# Paid in the last days of the period: probably on the next statement.
_LEFT_ENTRIES = """
    INSERT INTO recon_r (entry_id, status)
    SELECT entry_id, CASE WHEN day + $3::int > $2::date THEN 'in_transit' ELSE 'missing' END
    FROM recon_e WHERE NOT done AND day >= $1::date
"""


async def match(
    conn: Conn, statement_id: int, *, passes: tuple[Pass, ...] = PASSES
) -> dict[str, int]:
    """Needs an open transaction. Returns how many results have each status."""
    s = await conn.fetchrow(
        "SELECT account_id, period_from, period_to FROM ledger.bank_statements WHERE id = $1",
        statement_id,
    )
    assert s is not None
    # Busy and quiet accounts need different plans.
    await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")
    await conn.execute("DROP TABLE IF EXISTS pg_temp.recon_e, pg_temp.recon_l, pg_temp.recon_r")
    await conn.execute(_ENTRIES, s["account_id"], s["period_from"], s["period_to"], SHIFT_DAYS)
    await conn.execute(_LINES, statement_id)
    await conn.execute(
        "CREATE TEMP TABLE recon_r (line_id bigint, entry_id bigint, duplicate_of bigint,"
        " status text, days_late int, difference bigint) ON COMMIT DROP"
    )
    await conn.execute("ANALYZE recon_e; ANALYZE recon_l")
    for p in passes:
        if isinstance(p, Duplicates):
            await conn.execute(_DUPLICATES, DUPLICATE_DAYS)
        elif isinstance(p, Settle):
            for move in (_MOVE_ENTRY, _MOVE_LINE):
                while await conn.fetchval(move):
                    pass
        else:
            while await conn.fetchval(_pair_sql(p)):
                pass
    await conn.execute(_LEFT_LINES)
    await conn.execute(_LEFT_ENTRIES, s["period_from"], s["period_to"], SETTLE_DAYS)
    rows = await conn.fetch(
        """
        WITH saved AS (
          INSERT INTO ledger.recon_results
            (statement_id, line_id, entry_id, duplicate_of, status, days_late, difference)
          SELECT $1, line_id, entry_id, duplicate_of, status, days_late, difference
          FROM recon_r ORDER BY line_id, entry_id
          RETURNING status
        )
        SELECT status, count(*) AS n FROM saved GROUP BY 1 ORDER BY 1
        """,
        statement_id,
    )
    return {r["status"]: r["n"] for r in rows}
