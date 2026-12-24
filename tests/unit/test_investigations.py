from datetime import UTC, datetime
from typing import Any

import pytest

from evals.investigations import below, compare, hits
from evals.rings import join
from ledgerline.agent import rules
from ledgerline.agent.lookups import Book, Facts, Scope


def facts(account_id: int, **changes: Any) -> Facts:
    base: dict[str, Any] = {
        "name": "n", "currency": "USD", "payers": 1, "payees": 1, "payments_in": 2,
        "payments_out": 1, "received_minor": 1, "sent_minor": 1, "passed_on": 0,
    }  # fmt: skip
    return Facts(account_id=account_id, **{**base, **changes})


def test_rules() -> None:
    quiet_direct = facts(3, paid_to_start=1)
    quiet_shared = facts(2, shared=(3,))
    far = facts(1, hops_out=3)
    shop = facts(4, paid_by_start=1, payments_in=900, payers=400)
    assert [rules.score(f) for f in (quiet_direct, quiet_shared, far, shop)] == [6, 4, 2, 2]
    assert rules.rank([far, quiet_shared, shop, quiet_direct]) == [3, 2, 4, 1]
    assert not rules.suspicious(facts(9), [quiet_direct, shop, facts(5, payers=12)])
    assert rules.suspicious(facts(9), [facts(5, payers=12, paid_by_start=1)])
    assert rules.suspicious(facts(9, payees=8), [])


@pytest.mark.parametrize(
    ("minor", "currency", "text"),
    [
        (123_456, "USD", "1234.56 USD"),
        (5, "USD", "0.05 USD"),
        (-5, "USD", "-0.05 USD"),
        (0, "USD", "0.00 USD"),
        (1, "BTC", "0.00000001 BTC"),
        (2**53, "USD", "90071992547409.92 USD"),
        (7, "XXX", "7 XXX"),
    ],
)
def test_money_is_exact(minor: int, currency: str, text: str) -> None:
    now = datetime.now(UTC)
    book = Book(None, Scope(now, now), exponents={"USD": 2, "BTC": 8})  # type: ignore[arg-type]
    assert book.money(minor, currency) == text


def test_rings_join_through_shared_members() -> None:
    assert join([(1, 2), (5, 6), (2, 3), (7, 6)]) == [{1, 2, 3}, {5, 6, 7}]


def test_scoring() -> None:
    assert hits([1, 2, 3, 4], {2, 4, 9}, 3) == 1
    rows = [{"hits": {"llm": {"5": a}, "rules": {"5": b}}} for a, b in ((3, 1), (1, 1), (0, 1))]
    got = compare(rows, 5)
    assert (got["llm_better"], got["same"], got["rules_better"], got["extra_hits"]) == (1, 1, 1, 1)
    assert got["extra_hits_95"][0] < 0 < got["extra_hits_95"][1]


def test_gate_catches_every_kind_of_drop() -> None:
    def score(five: int, ten: int, caught: int, false: int) -> dict[str, Any]:
        flagged = {"laundering": caught, "innocent": false}
        return {"rules": {"5": {"hits": five}, "10": {"hits": ten}, "flagged": flagged}}

    base = score(5, 8, 4, 1)
    assert below(base, base) == []
    assert below(score(6, 9, 5, 0), base) == []
    assert below(score(4, 7, 3, 2), base) == [
        "rules@5", "rules@10", "rules detection", "rules false alarms",
    ]  # fmt: skip
    assert below({}, base) == ["rules"]
