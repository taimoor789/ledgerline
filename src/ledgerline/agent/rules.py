"""Decides who is suspicious: points for how an account relates to the start account.

An LLM given the same facts ranked much worse on held-out accounts, so it only explains.
The points were chosen on the dev split only. Textbook signs (many counterparties, money passed
on quickly) made the ranking worse there: they mostly pick out busy, innocent accounts.
"""

from ledgerline.agent.lookups import Facts

COLLECTOR = range(8, 26)  # enough counterparties to be a hub of a ring, too few for a business


def score(f: Facts) -> int:
    payments = f.payments_in + f.payments_out
    points = 4 if f.direct else 0
    points += 2 if f.shared else 0
    points += (payments <= 20) + (payments <= 5)
    points -= 2 if payments > 50 else 0
    return points


def rank(facts: list[Facts]) -> list[int]:
    """Most suspicious first. Ties go to the closest account, then the lowest id."""
    ordered = sorted(facts, key=lambda f: (-score(f), f.distance, f.account_id))
    return [f.account_id for f in ordered]


def suspicious(seed: Facts, others: list[Facts]) -> bool:
    """Is the start account, or anyone it deals with directly, a likely collector or distributor?"""
    return hub(seed) or any(f.direct and hub(f) for f in others)


def hub(f: Facts) -> bool:
    return max(f.payers, f.payees) in COLLECTOR
