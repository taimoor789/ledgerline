"""What a new practice bank holds, written out so the site can show it before the API answers.

uv run python -m ledgerline.bank.starter web/data/starter.json
"""

import json
import sys
from pathlib import Path
from typing import Any

from ledgerline.bank.practice import (
    BALANCES,
    CUSTOMERS,
    HISTORY,
    HOLD_FROM,
    MAX_CUSTOMERS,
    OPENED_DAYS_AGO,
    OUTSIDE,
    label,
    opening,
)


def starter() -> dict[str, Any]:
    """Ids are negative, so they can't be mistaken for real ones."""
    account_ids = {key: -11 - i for i, key in enumerate(BALANCES)}
    payable = sorted((name, key) for key, (name, can_pay) in OUTSIDE.items() if can_pay)
    owner = {key: (name, kind) for key, name, kind in CUSTOMERS}
    customers = [
        {
            "id": -1 - i,
            "name": name,
            "kind": kind,
            "accounts": [
                {
                    "id": account_ids[k],
                    "kind": account_kind,
                    "label": label(kind, account_kind),
                    "last_four": "",
                    "balance": BALANCES[k],
                }
                for k, account_kind in ((key, "checking"), (f"{key}+", "savings"))
                if k in BALANCES
            ],
        }
        for i, (key, name, kind) in enumerate(CUSTOMERS)
    ]

    def called(key: str, seen_by: str) -> str:
        if key in OUTSIDE:
            return OUTSIDE[key][0]
        name, kind = owner[key.rstrip("+")]
        if key.rstrip("+") == seen_by.rstrip("+"):
            return label(kind, "savings" if key.endswith("+") else "checking")
        return name

    balance = dict.fromkeys(BALANCES, 0)
    payments: list[dict[str, Any]] = []
    deposits = [
        (OPENED_DAYS_AGO, "09:00", "bank", key, amount, "Opening deposit")
        for key, amount in opening().items()
    ]
    for days, at, source, target, amount, note in [*deposits, *HISTORY]:
        for mine, other, signed in ((source, target, -amount), (target, source, amount)):
            if mine not in balance:
                continue
            balance[mine] += signed
            payments.append(
                {
                    "id": -1 - len(payments),
                    "entry_id": 0,
                    "account_id": account_ids[mine],
                    "days_ago": days,
                    "time": at,
                    "name": called(other, mine),
                    "note": note,
                    "amount": signed,
                    "balance": balance[mine],
                    "hold": None,
                }
            )
    return {
        "bank": {
            "customers": customers,
            "payees": [
                {"id": -31 - i, "name": name, "last_four": ""}
                for i, (name, _) in enumerate(payable)
            ],
            "decisions": {},
            "max_customers": MAX_CUSTOMERS,
            "hold_from": HOLD_FROM,
            "holds": [],
        },
        "payments": payments[::-1],  # newest first, like the API
    }


def written() -> str:
    return json.dumps(starter(), indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(written(), encoding="utf-8")
