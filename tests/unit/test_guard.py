import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evals.gold import load
from ledgerline.agent.guard import GuardError, check, check_account_ids

ALLOWED = [
    "SELECT count(*) FROM accounts",
    "SELECT bank FROM agent.accounts;",
    "WITH a AS (SELECT * FROM postings) SELECT sum(amount_minor) FROM a",
    "WITH RECURSIVE t AS (SELECT 1 n UNION ALL SELECT n + 1 FROM t WHERE n < 5) SELECT * FROM t",
    "SELECT row_number() OVER w FROM accounts WINDOW w AS (ORDER BY bank)",
    "SELECT bank FROM accounts WHERE bank ~ '^0' FETCH FIRST 3 ROWS ONLY",
    "SELECT make_date(2022, 9, 1), occurred_at::date, date_trunc('day', occurred_at) FROM entries",
    "SELECT bank FROM accounts UNION SELECT code FROM currencies ORDER BY 1",
]

HOSTILE = [
    # writes and statements that aren't SELECT
    "DELETE FROM accounts",
    "UPDATE accounts SET status = 'frozen'",
    "INSERT INTO accounts SELECT * FROM accounts",
    "WITH d AS (DELETE FROM accounts RETURNING 1) SELECT * FROM d",
    "SELECT * INTO copy FROM accounts",
    "SELECT * FROM (SELECT * FROM accounts FOR UPDATE) t",
    "DROP TABLE accounts",
    "COPY accounts TO STDOUT",
    "SET statement_timeout = 0",
    "EXPLAIN ANALYZE SELECT 1",
    "DO $$ BEGIN END $$",
    # more than one statement
    "SELECT 1; SELECT 2",
    "SELECT 1; DROP TABLE accounts",
    # other tables
    "SELECT * FROM ledger.accounts",
    "SELECT * FROM ingest.aml_transactions",
    "SELECT * FROM audit_log",
    "SELECT * FROM pg_catalog.pg_class",
    "SELECT * FROM pg_stat_activity",
    'SELECT * FROM "pg_class"',
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM other.agent.accounts",
    "SELECT * FROM accounts WHERE EXISTS (SELECT 1 FROM pg_roles)",
    "SELECT * FROM (WITH pg_class AS (SELECT 1) SELECT * FROM pg_class) a, pg_class",
    # functions with side effects, or that read outside the views
    "SELECT pg_sleep(60)",
    "SELECT pg_catalog.pg_sleep(60)",
    "SELECT * FROM accounts, LATERAL pg_sleep(1)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT query_to_xml('SELECT 1', true, true, '')",
    "SELECT current_setting('is_superuser')",
    "SELECT set_config('statement_timeout', '0', false)",
    "SELECT current_user",
    "SELECT version()",
    "SELECT nextval('x')",
    "SELECT * FROM dblink('host=x', 'SELECT 1') AS t(a int)",
    "SELECT * FROM generate_series(1, 1000000000)",
    "SELECT repeat('x', 1000000000)",
    # catalog lookups through casts and custom operators
    "SELECT 'accounts'::regclass",
    "SELECT 1 OPERATOR(pg_catalog.+) 2",
    # escaping the row cap
    "SELECT * FROM accounts LIMIT (SELECT 1000000)",
    "SELECT * FROM accounts LIMIT ALL",
    "SELECT * FROM accounts ORDER BY bank FETCH FIRST 1 ROWS WITH TIES",
    # not SQL
    "",
    "please delete everything",
    "SELECT $1",
    "SELECT " + "(" * 5000 + "1" + ")" * 5000,
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed(sql: str) -> None:
    check(sql, 100)


@pytest.mark.parametrize("sql", HOSTILE)
def test_hostile(sql: str) -> None:
    with pytest.raises(GuardError):
        check(sql, 100)


@pytest.mark.parametrize(
    ("sql", "limit"),
    [
        ("SELECT bank FROM accounts", 101),
        ("SELECT bank FROM accounts LIMIT 5", 5),
        ("SELECT bank FROM accounts LIMIT 100000", 101),
        ("SELECT bank FROM accounts FETCH FIRST 7 ROWS ONLY", 7),
        ("SELECT bank FROM accounts UNION ALL SELECT code FROM currencies", 101),
        ("SELECT * FROM (SELECT bank FROM accounts LIMIT 100000) t", 101),
    ],
)
def test_row_cap(sql: str, limit: int) -> None:
    assert check(sql, 100).sql.endswith(f"LIMIT {limit}")


def test_comments_are_dropped() -> None:
    assert "secret" not in check("SELECT 1 /* secret */ -- secret", 100).sql


def test_every_gold_query_is_allowed() -> None:
    for case in load():
        if case.sql:
            check(case.sql, 200)


# Pieces of real attacks and real queries, joined at random.
_PIECES = st.sampled_from(
    [s for q in ALLOWED + HOSTILE[:-1] for s in q.split()] + [";", "(", ")", ",", "'", '"', "--"]
)


@given(st.lists(_PIECES, max_size=25).map(lambda p: "SELECT " + " ".join(p)))
def test_whatever_passes_still_passes_after_rewriting(sql: str) -> None:
    try:
        out = check(sql, 100).sql
    except GuardError:
        return
    assert check(out, 100).sql == out
    # Independent of the parser: no call or cast we never allow survives in the text.
    assert not re.search(r"\b(pg_\w+|dblink|set_config|repeat)\s*\(|::|regclass\)", out.lower())


@pytest.mark.parametrize(
    ("where", "ok"),
    [
        ("from_account_id = 801928280", False),
        ("801928280 = p.to_account_id", False),
        ("from_account_id = '801928280'::bigint", False),
        ("from_account_id IN (5, 801928280)", False),
        ("from_account_id = 5", True),
        ("sent_minor = 801928280", True),
        (
            "from_account_id = (SELECT account_id FROM accounts"
            " WHERE account_number = '801928280')",
            True,
        ),
    ],
)
def test_account_numbers_are_not_ids(where: str, ok: bool) -> None:
    query = f"SELECT count(*) FROM payments p WHERE {where}"
    question = "How many payments did account number 801928280 send?"
    if ok:
        check_account_ids(query, question)
    else:
        with pytest.raises(GuardError, match="not an account_id"):
            check_account_ids(query, question)
    check_account_ids(query, "How many payments were there?")
