"""A small, fixed dataset for CI, using banks and accounts that the gold questions name."""

import random
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ledgerline.ingest.aml import CURRENCY_CODES
from tests.aml_model import EXPONENT, Row, write_csv

FORMATS = ["Cheque", "Credit Card", "ACH", "Cash", "Reinvestment", "Wire"]
NAMES = list(CURRENCY_CODES)
BANKS = ["070", "012", "010", "001", "003", "0211", "0220"]


def rows(n: int = 4000, seed: int = 4) -> list[Row]:
    rng = random.Random(seed)
    busy = [("070", "100428660", ["US Dollar"]), ("070", "1004286A8", ["US Dollar"])]
    many = [("0213", "80C93DF00", NAMES[:10])]
    # One bank with an account in every currency.
    many += [("012", f"C{i:02d}", [name]) for i, name in enumerate(NAMES)]
    rest = [
        (rng.choice(BANKS), f"8{i:03d}", ["US Dollar" if rng.random() < 0.5 else rng.choice(NAMES)])
        for i in range(250)
    ]
    receive_only = [(rng.choice(BANKS), f"9{i:03d}", ["Euro"]) for i in range(20)]
    out = []
    for i in range(n):
        src = rng.choice(busy) if rng.random() < 0.15 else rng.choice(many + rest)
        roll = rng.random()
        dst = src if roll < 0.12 else rng.choice(busy + many + rest + receive_only)
        pay = rng.choice(src[2])
        recv = pay if src is dst or pay in dst[2] else rng.choice(dst[2])
        paid = _amount(rng, pay)
        kind = "Bitcoin" if "Bitcoin" in (pay, recv) else rng.choice(FORMATS)
        if src is dst and pay != "Bitcoin":
            kind = "Reinvestment"
        # Most activity in the first ten days, then a thin tail, like the real file.
        day = rng.randint(0, 9) if i % 50 else rng.randint(10, 17)
        out.append(
            Row(
                ts=datetime(2022, 9, 1) + timedelta(days=day, minutes=rng.randint(0, 1439)),
                from_bank=src[0],
                from_account=src[1],
                to_bank=dst[0],
                to_account=dst[1],
                paid=paid,
                pay_currency=pay,
                received=paid if pay == recv else _amount(rng, recv),
                recv_currency=recv,
                payment_format=kind,
            )
        )
    # A same-day round trip, so that question has a non-zero answer.
    a, b = ("001", "R1"), ("010", "R2")
    for hour, (s, r) in enumerate([(a, b), (b, a)]):
        out.append(
            Row(
                datetime(2022, 9, 3, 9 + hour), *s, *r, Decimal(900), "US Dollar",
                Decimal(900), "US Dollar", "Wire",
            )
        )  # fmt: skip
    return out


def _amount(rng: random.Random, currency: str) -> Decimal:
    # Long-tailed, so averages, medians and size bands all differ.
    minor = int(10 ** rng.uniform(2, 8.5))
    return Decimal(minor).scaleb(-EXPONENT[CURRENCY_CODES[currency]])


if __name__ == "__main__":
    write_csv(Path(sys.argv[1]), rows())
