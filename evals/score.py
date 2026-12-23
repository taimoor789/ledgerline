"""Execution accuracy: do two result sets hold the same answer?"""

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from itertools import permutations
from typing import Any

Row = tuple[Any, ...]
MAX_COLUMNS = 6


def same_result(gold: Sequence[Row], got: Sequence[Row], *, ordered: bool) -> bool:
    """Same rows, same number of columns. Column names and column order don't matter;
    row order matters only when the question asked for one."""
    if len(gold) != len(got):
        return False
    if not gold:
        return True
    width = len(gold[0])
    if len(got[0]) != width or width > MAX_COLUMNS:
        return False
    want = [_row(r) for r in gold]
    have = [_row(r) for r in got]
    for order in permutations(range(width)):
        moved = [tuple(r[i] for i in order) for r in have]
        if moved == want if ordered else Counter(moved) == Counter(want):
            return True
    return False


def _row(row: Row) -> Row:
    return tuple(_value(v) for v in row)


def _value(v: Any) -> Any:
    """One form per value, tagged by kind so 1 never equals '1' or true."""
    if isinstance(v, bool) or v is None:
        return ("bool", v)
    if isinstance(v, int | Decimal):
        return ("number", Decimal(v).normalize())
    if isinstance(v, float):
        return ("number", Decimal(repr(v)).normalize())
    if isinstance(v, datetime):
        return ("time", v.astimezone(UTC) if v.tzinfo else v.replace(tzinfo=UTC))
    if isinstance(v, date):
        # A date and that day's midnight are the same answer to "which day".
        return ("time", datetime.combine(v, time(), UTC))
    return ("text", str(v))
