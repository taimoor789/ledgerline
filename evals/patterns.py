"""A small dataset for CI with labelled laundering rings hidden in ordinary payments."""

import random
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

from tests.aml_model import Row, write_csv

T0 = datetime(2022, 9, 1)
FORMATS = ["Cheque", "Credit Card", "ACH", "Cash", "Wire"]


def _pay(rng: random.Random, src: str, dst: str, hour: float, cents: int, bad: bool) -> Row:
    amount = Decimal(cents).scaleb(-2)
    return Row(
        ts=T0 + timedelta(minutes=round(hour * 60)), from_bank="001", from_account=src,
        to_bank="001", to_account=dst, paid=amount, pay_currency="US Dollar", received=amount,
        recv_currency="US Dollar", payment_format=rng.choice(FORMATS), laundering=bad,
    )  # fmt: skip


def rows(rings: int = 16, background: int = 2500, seed: int = 5) -> list[Row]:
    rng = random.Random(seed)
    people = [f"P{i:03d}" for i in range(400)]
    # Shops and employers: busy but innocent, so size alone misleads.
    busy = [f"BIZ{i}" for i in range(6)]
    out = []
    for _ in range(background):
        a, b = rng.sample(people, 2)
        roll = rng.random()
        if roll < 0.15:
            a = rng.choice(busy)
        elif roll < 0.3:
            b = rng.choice(busy)
        out.append(_pay(rng, a, b, rng.uniform(0, 239), rng.randint(500, 900_000), False))
    for i in range(rings):
        crew = [f"P{j:03d}" for j in range(i * 9, i * 9 + rng.randint(6, 9))]
        out += _ring(rng, crew, ["fan_in", "fan_out", "chain", "cycle"][i % 4])
    return out


def _ring(rng: random.Random, crew: list[str], kind: str) -> list[Row]:
    boss, rest = crew[0], crew[1:]
    t = rng.uniform(10, 120)
    total = rng.randint(200_000, 900_000)
    if kind == "fan_in":  # many pay the boss, who moves it on
        parts = [_pay(rng, m, boss, t + k * 2, total // len(rest), True)
                 for k, m in enumerate(rest[:-1])]  # fmt: skip
        return [*parts, _pay(rng, boss, rest[-1], t + 24, total * 9 // 10, True)]
    if kind == "fan_out":
        return [_pay(rng, boss, m, t + k * 2, total // len(rest), True) for k, m in enumerate(rest)]
    path = [*crew, boss] if kind == "cycle" else crew
    return [
        # Each hop keeps a small cut.
        _pay(rng, a, b, t + k * 7, total * (100 - 2 * k) // 100, True)
        for k, (a, b) in enumerate(pairwise(path))
    ]


if __name__ == "__main__":
    write_csv(Path(sys.argv[1]), rows())
