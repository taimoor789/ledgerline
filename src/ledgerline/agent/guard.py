"""Checks LLM-written SQL before it runs.

The database role is the real boundary: agent_reader can only read five views. The guard
covers what privileges can't: system catalogs, functions with side effects, and unbounded
results. It is an allowlist: anything it doesn't recognise is rejected.
"""

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

SCHEMA = "agent"
TABLES = frozenset({"accounts", "entries", "postings", "payments", "currencies"})
MAX_SQL_CHARS = 10_000

# Query structure and operators. No DML, DDL, SET, COPY, INTO or row locks.
_NODES = (
    exp.Select, exp.SetOperation, exp.Subquery, exp.With, exp.CTE, exp.From, exp.Join,
    exp.Lateral, exp.Values, exp.Tuple, exp.Where, exp.Group, exp.Having, exp.Order,
    exp.Ordered, exp.Limit, exp.Offset, exp.Fetch, exp.LimitOptions, exp.Distinct,
    exp.Window, exp.WindowSpec, exp.Filter, exp.WithinGroup, exp.Rollup,
    exp.Cube, exp.GroupingSets, exp.Table, exp.TableAlias, exp.Alias, exp.Column, exp.Star,
    exp.Identifier, exp.Var, exp.Literal, exp.Boolean, exp.Null, exp.Paren, exp.Interval,
    exp.IntervalSpan, exp.DataType, exp.DataTypeParam, exp.Array, exp.Case, exp.If, exp.Cast,
    exp.AtTimeZone, exp.And, exp.Or, exp.Not, exp.Neg, exp.Add, exp.Sub, exp.Mul, exp.Div,
    exp.IntDiv, exp.Mod, exp.Pow, exp.DPipe, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT,
    exp.LTE, exp.Is, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Between, exp.In, exp.Like, exp.ILike,
    exp.Any, exp.All, exp.Exists, exp.Escape,
)  # fmt: skip

# Functions sqlglot parses into their own node types.
_FUNCTIONS = (
    exp.Count, exp.CountIf, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Stddev, exp.StddevPop,
    exp.StddevSamp, exp.Variance, exp.VariancePop, exp.PercentileCont, exp.PercentileDisc,
    exp.Mode, exp.LogicalAnd, exp.LogicalOr, exp.RowNumber, exp.Rank, exp.DenseRank,
    exp.PercentRank, exp.CumeDist, exp.Ntile, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue,
    exp.NthValue, exp.Coalesce, exp.Nullif, exp.Greatest, exp.Least, exp.Abs, exp.Round,
    exp.Ceil, exp.Floor, exp.Trunc, exp.Sign, exp.Sqrt, exp.TimestampTrunc, exp.DateTrunc,
    exp.Extract, exp.ToChar, exp.TimeToStr, exp.StrToDate, exp.StrToTime, exp.Lower, exp.Upper,
    exp.Trim, exp.Length, exp.Substring, exp.Left, exp.Right, exp.SplitPart, exp.StrPosition,
    exp.Concat, exp.ConcatWs, exp.CurrentDate, exp.DateFromParts, exp.RegexpLike, exp.GroupConcat,
    exp.CurrentTimestamp,
)  # fmt: skip

# Functions it leaves as plain names.
_NAMED = frozenset({"date_part", "make_interval", "bool_and", "bool_or", "power"})

# Casting to a catalog type such as regclass would read the catalog.
_TYPES = frozenset(
    getattr(exp.DataType.Type, t)
    for t in (
        "SMALLINT", "INT", "BIGINT", "DECIMAL", "TEXT", "VARCHAR", "CHAR", "BOOLEAN", "DATE",
        "TIME", "TIMESTAMP", "TIMESTAMPTZ", "TIMESTAMPNTZ", "INTERVAL", "DOUBLE", "FLOAT",
        "ARRAY",
    )
    if hasattr(exp.DataType.Type, t)
)  # fmt: skip


class GuardError(Exception):
    """The SQL is not allowed. The message is safe to show and to send back to the LLM."""


@dataclass(frozen=True)
class Checked:
    sql: str
    max_rows: int


def check(sql: str, max_rows: int) -> Checked:
    """Return SQL regenerated from the checked syntax tree, so what ran is what was checked."""
    if len(sql) > MAX_SQL_CHARS:
        raise GuardError("query is too long")
    # One row over the cap, so the caller can tell a full result from a cut one.
    out = _rewrite(sql, max_rows + 1)
    # Read our own output back. If it doesn't mean the same thing, don't run it.
    if _rewrite(out, max_rows + 1) != out:
        raise GuardError("could not parse the query reliably")
    return Checked(out, max_rows)


def check_account_ids(sql: str, question: str) -> None:
    """An account number used as an account_id matches nothing and looks like a real zero."""
    numbers = set(re.findall(r"\b\d{9}\b", question))
    if not numbers:
        return
    for node in sqlglot.parse_one(sql, dialect="postgres").find_all(exp.EQ, exp.In):
        sides = [node.this, *([node.expression] if isinstance(node, exp.EQ) else node.expressions)]
        bare = [_unwrap(s) for s in sides]
        if not any(isinstance(s, exp.Column) and s.name.endswith("account_id") for s in bare):
            continue
        for s in bare:
            if isinstance(s, exp.Literal) and s.this in numbers:
                raise GuardError(
                    f"{s.this} is an account_number, not an account_id;"
                    " find its account_id values in accounts"
                )


def _unwrap(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.Paren | exp.Cast):
        node = node.this
    return node


def _rewrite(sql: str, cap: int) -> str:
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="postgres") if s is not None]
    except (SqlglotError, RecursionError) as e:
        raise GuardError("could not parse the query") from e
    if len(statements) != 1:
        raise GuardError("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise GuardError("only SELECT queries are allowed")
    ctes = _cte_names(tree)
    for node in tree.walk():
        _check_node(node, ctes)
    _cap_rows(tree, cap)
    return tree.sql(dialect="postgres", comments=False)


def _cte_names(tree: exp.Expr) -> frozenset[str]:
    names = set()
    for cte in tree.find_all(exp.CTE):
        name = cte.alias.lower()
        # Otherwise a CTE in one subquery could vouch for a real catalog table in another.
        if name.startswith("pg_"):
            raise GuardError(f"name not allowed: {name}")
        names.add(name)
    return frozenset(names)


def _check_node(node: exp.Expr, ctes: frozenset[str]) -> None:
    if isinstance(node, exp.Table):
        _check_table(node, ctes)
    elif isinstance(node, exp.DataType):
        if node.this not in _TYPES:
            raise GuardError(f"type not allowed: {node.sql(dialect='postgres')}")
    elif isinstance(node, exp.Anonymous):
        if str(node.this).lower() not in _NAMED:
            raise GuardError(f"function not allowed: {node.this}")
    elif isinstance(node, exp.Select):
        # Clauses held as plain arguments, not nodes of their own kind.
        for clause in ("into", "locks"):
            if node.args.get(clause):
                raise GuardError(f"clause not allowed: {clause}")
    elif not isinstance(node, _NODES + _FUNCTIONS):
        what = "function" if isinstance(node, exp.Func) else "syntax"
        raise GuardError(f"{what} not allowed: {node.key}")


def _check_table(table: exp.Table, ctes: frozenset[str]) -> None:
    if not isinstance(table.this, exp.Identifier):
        raise GuardError("table functions are not allowed")
    name = table.name if table.this.args.get("quoted") else table.name.lower()
    if table.catalog:
        raise GuardError("cross-database names are not allowed")
    if table.db:
        if table.db.lower() != SCHEMA or name not in TABLES:
            raise GuardError(f"table not allowed: {table.db}.{table.name}")
    elif name not in TABLES and name.lower() not in ctes:
        raise GuardError(f"table not allowed: {table.name}")


def _cap_rows(tree: exp.Select | exp.SetOperation, cap: int) -> None:
    current = tree.args.get("limit")
    if current is not None:
        value = current.args.get("count") if isinstance(current, exp.Fetch) else current.expression
        options = current.args.get("limit_options")
        if options and (options.args.get("with_ties") or options.args.get("percent")):
            raise GuardError("FETCH with TIES or PERCENT is not allowed")
        if not isinstance(value, exp.Literal) or value.is_string or not value.this.isdigit():
            raise GuardError("LIMIT must be a plain number")
        cap = min(cap, int(value.this))
    tree.set("limit", exp.Limit(expression=exp.Literal.number(cap)))
