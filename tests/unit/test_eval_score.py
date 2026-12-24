from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from evals.gold import load
from evals.run import below
from evals.score import same_result

A = [(1, "x"), (2, "y")]


@pytest.mark.parametrize(
    ("gold", "got", "ordered", "same"),
    [
        (A, [(2, "y"), (1, "x")], False, True),
        (A, [(2, "y"), (1, "x")], True, False),
        (A, [("x", 1), ("y", 2)], True, True),  # column order is free
        (A, [(1, "y"), (2, "x")], False, False),  # pairing isn't
        (A, [(1, "x")], False, False),
        (A, [(1, "x", 0), (2, "y", 0)], False, False),  # extra column
        ([(1,), (1,), (2,)], [(1,), (2,), (2,)], False, False),  # duplicates count
        ([(5,)], [(Decimal("5.00"),)], False, True),
        ([(Decimal("0.33"),)], [(Decimal("0.34"),)], False, False),
        ([(0.5,)], [(Decimal("0.5"),)], False, True),
        ([(1,)], [("1",)], False, False),
        ([(1,)], [(True,)], False, False),
        ([(None,)], [(0,)], False, False),
        ([], [], False, True),
        ([], [(None,)], False, False),
        ([(date(2022, 9, 5),)], [(datetime(2022, 9, 5, tzinfo=UTC),)], False, True),
        ([(date(2022, 9, 5),)], [(datetime(2022, 9, 5),)], False, True),
        (
            [(datetime(2022, 9, 5, 12, tzinfo=UTC),)],
            [(datetime(2022, 9, 5, 14, tzinfo=timezone(timedelta(hours=2))),)],
            False,
            True,
        ),
    ],
)
def test_same_result(gold: list, got: list, ordered: bool, same: bool) -> None:  # type: ignore[type-arg]
    assert same_result(gold, got, ordered=ordered) is same


def test_gold_set_shape() -> None:
    cases = load()
    assert len({c.id for c in cases}) == len({c.question for c in cases}) == len(cases)
    assert Counter(c.sql is None for c in cases) == {False: 150, True: 20}
    assert Counter(c.difficulty for c in cases) == {
        "easy": 50,
        "medium": 55,
        "hard": 45,
        "unanswerable": 20,
    }


def test_baseline_catches_drops_and_missing_groups() -> None:
    base = {"a": {"correct": 2, "total": 3}, "b": {"correct": 1, "total": 1}}
    assert below(base, base) == []
    assert below({"a": {"correct": 3, "total": 3}, "b": base["b"]}, base) == []
    assert below({"a": {"correct": 1, "total": 3}}, base) == ["a", "b"]
    assert below({"a": {"correct": 2, "total": 4}, "b": base["b"]}, base) == ["a"]
