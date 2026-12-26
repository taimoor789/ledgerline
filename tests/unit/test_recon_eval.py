"""The scorer, checked by hand on a tiny statement. A wrong scorer would make every number wrong."""

import json
import random
from datetime import date
from typing import Any

import pytest

from evals.recon import Error, Payment, Statement, _wrong, alike, below, make, score, summarize
from ledgerline.agent.reconcile import Item, Leftovers, ReplyError, _parse

D1, D10 = date(2022, 9, 1), date(2022, 9, 10)
# Entries 1 and 2 can't be told apart.
PAID = [
    Payment(1, D1, -500, "001-A", "Wire"),
    Payment(2, D1, -500, "001-A", "Wire"),
    Payment(3, D1, -900, "001-B", "Wire"),
]
SAME = alike(PAID)


def result(
    status: str, line: int | None = None, entry: int | None = None, copy_of: int | None = None
) -> dict[str, Any]:
    return {"status": status, "line": line, "entry_id": entry, "duplicate_of": copy_of}


def graded(errors: list[Error], *results: dict[str, Any]) -> tuple[int, int, dict[str, int]]:
    s = score(Statement([], errors), list(results), SAME)
    return s["exact"].total(), s["noticed"].total(), dict(s["false_alarms"])


def test_naming_a_twin_is_right() -> None:
    assert graded([Error("missing", 1)], result("missing", entry=2)) == (1, 1, {})


def test_wrong_name_is_noticed_only() -> None:
    errors = [Error("amount_off", 3, 0)]
    found = result("unexplained", 0), result("missing", entry=3)
    assert graded(errors, *found) == (0, 1, {})


def test_one_error_excuses_one_flag_per_side() -> None:
    errors = [Error("missing", 1)]
    found = result("missing", entry=1), result("missing", entry=2)
    assert graded(errors, *found) == (1, 1, {"missing": 1})


def test_flags_without_an_error_are_false_alarms() -> None:
    found = result("matched", 0, 3), result("in_transit", entry=1), result("unknown_party", 4)
    assert graded([], *found) == (0, 0, {"unknown_party": 1})


def test_either_copy_may_be_the_duplicate() -> None:
    errors = [Error("duplicated", 3, 1)]
    assert graded(errors, result("matched", 1, 3), result("duplicated", 0, copy_of=1)) == (1, 1, {})
    assert graded([], result("matched", 1, 3), result("duplicated", 0, copy_of=1)) == (
        0, 0, {"duplicated": 1},
    )  # fmt: skip


def test_silence_misses_everything() -> None:
    assert graded([Error("missing", 1), Error("date_shifted", 3, 0)]) == (0, 0, {})


def test_totals_and_gate() -> None:
    one = score(Statement([], [Error("missing", 1)]), [result("missing", entry=1)], SAME)
    none = score(Statement([], [Error("missing", 1)]), [result("unexplained", 0)], SAME)
    s = summarize([one, none])
    assert (s["planted"], s["caught_and_named"], s["false_alarms"]) == (2, 1, 1)
    assert below(s, s) == []
    better = {**s, "caught_and_named": 2, "false_alarms": 0}
    assert below(s, better) == ["caught_and_named", "false_alarms"]
    assert below(better, s) == []


def test_wrong_amounts_are_wrong_and_keep_their_direction() -> None:
    rng = random.Random(0)
    for _ in range(3_000):
        amount = rng.choice([1, -1]) * rng.randint(1, 10**7)
        bad = _wrong(rng, amount)
        assert bad != amount
        assert (bad > 0) == (amount > 0)


@pytest.mark.parametrize("seed", range(20))
def test_every_planted_error_points_at_its_line(seed: int) -> None:
    paid = [
        Payment(i, date(2022, 9, 1 + i % 10), -1_000 - i, "001-A12345", "Wire")
        for i in range(1, 200)
    ]
    s = make(random.Random(seed), paid, D1, D10)
    by_id = {p.entry_id: p for p in paid}
    assert s.errors
    assert all(D1 <= x.posted_on <= D10 for x in s.lines)
    for e in s.errors:
        assert (e.line is None) == (e.kind == "missing")
        if e.line is not None and e.entry_id is not None:
            line, p = s.lines[e.line], by_id[e.entry_id]
            assert (line.amount == p.amount) == (e.kind != "amount_off")
            late = (line.posted_on - p.day).days
            # The second copy of a duplicate can print a day after the first.
            assert late > 3 if e.kind == "date_shifted" else 0 <= late <= 3


PAIR = {"line": 1, "entry": 7, "reason": "same day"}


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        [],
        {"pairs": []},
        {"pairs": [], "summary": ""},
        {"pairs": {}, "summary": "ok"},
        {"pairs": [{"line": 1, "entry": 7}], "summary": "ok"},
        {"pairs": [{**PAIR, "reason": ""}], "summary": "ok"},
        {"pairs": [{**PAIR, "line": True}], "summary": "ok"},
        {"pairs": [{**PAIR, "line": 2}], "summary": "ok"},
        {"pairs": [PAIR, PAIR], "summary": "ok"},
    ],
)
def test_bad_suggestions_are_rejected(reply: Any) -> None:
    item = Item(1, "2022-09-01", -5, "CASH OUT"), Item(7, "2022-09-01", -6, "Cash")
    left = Leftovers("USD", 2, [item[0]], [item[1]])
    with pytest.raises(ReplyError):
        _parse(reply if isinstance(reply, str) else json.dumps(reply), left)
    assert _parse(json.dumps({"pairs": [PAIR], "summary": "ok"}), left) == ([PAIR], "ok")
