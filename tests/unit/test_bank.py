from pathlib import Path

import pytest

from ledgerline.bank import names, practice, starter


def test_names_are_unique_and_repeatable() -> None:
    numbers = [f"{n:09X}" for n in range(125_000)]
    made = names.generate(reversed(numbers))
    assert len(set(made.values())) == len(numbers)
    assert made == names.generate(numbers)
    assert all(len(name.split()) == 2 for name in made.values())


def test_too_many_accounts() -> None:
    with pytest.raises(ValueError, match="names for"):
        names.generate(map(str, range(200_000)))


def test_the_starting_history_never_overdraws() -> None:
    balance = practice.opening()
    assert all(v > 0 for v in balance.values())
    assert list(practice.HISTORY) == sorted(practice.HISTORY, key=lambda h: (-h[0], h[1]))
    for _, _, source, target, amount, _ in practice.HISTORY:
        if source in balance:
            balance[source] -= amount
            assert balance[source] >= 0
        if target in balance:
            balance[target] += amount
    assert balance == practice.BALANCES


def test_the_site_ships_the_current_starting_bank() -> None:
    path = Path(__file__).parents[2] / "web/data/starter.json"
    assert path.read_text(encoding="utf-8") == starter.written()
