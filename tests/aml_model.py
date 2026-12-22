"""An independent, row-by-row model of what loading an IBM AML CSV should produce."""

import csv
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from ledgerline.ingest.aml import CURRENCY_CODES, external_ref

EXPONENT = {code: 8 if code == "BTC" else 2 for code in CURRENCY_CODES.values()}
HEADER = [
    "Timestamp",
    "From Bank",
    "Account",
    "To Bank",
    "Account",
    "Amount Received",
    "Receiving Currency",
    "Amount Paid",
    "Payment Currency",
    "Payment Format",
    "Is Laundering",
]


@dataclass(frozen=True)
class Row:
    ts: datetime
    from_bank: str
    from_account: str
    to_bank: str
    to_account: str
    paid: Decimal
    pay_currency: str  # IBM name, e.g. "US Dollar"
    received: Decimal
    recv_currency: str
    payment_format: str = "ACH"
    laundering: bool = False

    @property
    def pay_code(self) -> str:
        return CURRENCY_CODES[self.pay_currency]

    @property
    def recv_code(self) -> str:
        return CURRENCY_CODES[self.recv_currency]

    @property
    def payer(self) -> str:
        return external_ref(self.from_bank, self.from_account, self.pay_code)

    @property
    def payee(self) -> str:
        return external_ref(self.to_bank, self.to_account, self.recv_code)


def minor(amount: Decimal, code: str) -> int:
    scaled = amount.scaleb(EXPONENT[code])
    assert scaled == scaled.to_integral_value()
    return int(scaled)


def write_csv(path: Path, rows: list[Row]) -> Path:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for r in rows:
            w.writerow(
                [
                    r.ts.strftime("%Y/%m/%d %H:%M"),
                    r.from_bank,
                    r.from_account,
                    r.to_bank,
                    r.to_account,
                    format(r.received, "f"),
                    r.recv_currency,
                    format(r.paid, "f"),
                    r.pay_currency,
                    r.payment_format,
                    "1" if r.laundering else "0",
                ]
            )
    return path


def in_ledger_order(rows: list[Row]) -> list[Row]:
    return [r for _, r in sorted(enumerate(rows), key=lambda t: (t[1].ts, t[0]))]


@dataclass
class Expected:
    openings: dict[str, int]  # holder-side opening deposit per account ref
    balances: dict[str, int]  # final holder-side balance per account ref
    fx_rows: int


def expect(rows: list[Row]) -> Expected:
    running: dict[str, int] = defaultdict(int)
    low: dict[str, int] = defaultdict(int)
    for r in in_ledger_order(rows):
        running[r.payer] -= minor(r.paid, r.pay_code)
        running[r.payee] += minor(r.received, r.recv_code)
        for ref in {r.payer, r.payee}:
            low[ref] = min(low[ref], running[ref])
    openings = {ref: -v for ref, v in low.items() if v < 0}
    balances = {ref: running[ref] + openings.get(ref, 0) for ref in running}
    return Expected(openings, balances, sum(r.pay_code != r.recv_code for r in rows))


def sample(n: int, seed: int = 0) -> list[Row]:
    """A synthetic IBM-format file: one busy account, some FX, some bitcoin, 3 days."""
    rng = random.Random(seed)
    t0 = datetime(2022, 9, 1)
    accounts = [("001", "HOT")] + [(f"{rng.randint(1, 30):03d}", f"A{i}") for i in range(300)]
    names = list(CURRENCY_CODES)
    out = []
    for _ in range(n):
        src = accounts[0] if rng.random() < 0.2 else rng.choice(accounts)
        dst = rng.choice(accounts)
        pay = "US Dollar" if rng.random() < 0.8 else rng.choice(names)
        recv = pay if rng.random() < 0.9 else rng.choice(names)
        paid = Decimal(rng.randint(1, 10**7)).scaleb(-EXPONENT[CURRENCY_CODES[pay]])
        received = paid if pay == recv else Decimal(rng.randint(1, 10**7)).scaleb(-2)
        if recv == "Bitcoin" and pay != recv:
            received = Decimal(rng.randint(1, 10**6)).scaleb(-8)
        out.append(
            Row(
                ts=t0 + timedelta(minutes=rng.randint(0, 3 * 24 * 60 - 1)),
                from_bank=src[0],
                from_account=src[1],
                to_bank=dst[0],
                to_account=dst[1],
                paid=paid,
                pay_currency=pay,
                received=received,
                recv_currency=recv,
                payment_format=rng.choice(["ACH", "Wire", "Cheque", "Cash"]),
                laundering=rng.random() < 0.01,
            )
        )
    return out


if __name__ == "__main__":
    write_csv(Path(sys.argv[1]), sample(int(sys.argv[2])))
