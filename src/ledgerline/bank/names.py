"""Shows made-up business names instead of the dataset's account numbers.

The agent never sees them. Names become numbers on the way in and numbers become names on the way
out, so prompts and evals stay the same.
"""

import re
from collections.abc import Iterable
from itertools import pairwise
from typing import Any

import asyncpg

_NUMBER = re.compile(r"\b[0-9A-F]{9}\b")
# Dropped before a name: "account number Galanto Timber" reads badly.
_LABEL = r"(?:\b(?:[Tt]he )?[Aa]ccount (?:number |id |ID )?)?"
_WORD = re.compile(r"[A-Za-z]+")

_STARTS = (
    "Al Am Ar Bal Bel Ber Bor Bran Cal Cam Car Cor Dal Dar Del Dor Dun El Fal Far Fen Fer Gal Gar"
    " Gil Hal Har Hel Hol Jas Kel Ken Kir Lan Lar Lin Lor Mal Mar Mel Mer Mon Nor Or Pal Pel Per"
    " Quil Ran Ros Sal Sel Sol Tal Tar Tel Thor Tor Val Var Ver Wal Wes Win Yar Zan"
)
_ENDS = (
    "ado amar anto aven avia bourne brook by dale den dine dor drey ell enza era ett field fina"
    " ford gate grove ham hurst ida iden ington ira isk land lea ley lock mere mont more nova ola"
    " ona ora oven ridge rin rona sby stead stow tane thorpe ton tova vale vane vell vick wick wyn"
)
_KINDS = (
    "Trading Holdings Imports Exports Supply Foods Textiles Logistics Freight Motors Metals Timber"
    " Ceramics Optics Printing Packaging Furniture Interiors Joinery Fabrics Hardware Electronics"
    " Machinery Tools Marine Aviation Produce Dairy Seeds Farms Glass Plastics Paper Books Media"
    " Design Studios Lighting Plumbing Roofing Flooring Garments Leather Jewels Instruments"
)


def generate(numbers: Iterable[str]) -> dict[str, str]:
    """A different name for each number, the same on every run."""
    stems = sorted({a + b for a in _STARTS.split() for b in _ENDS.split()})
    kinds = _KINDS.split()
    total = len(stems) * len(kinds)
    ordered = sorted(numbers)
    if len(ordered) > total:
        raise ValueError(f"only {total} names for {len(ordered)} accounts")
    step = 1_000_003  # prime, so neighbours get unrelated names and none repeats
    assert total % step
    out = {}
    for i, number in enumerate(ordered):
        stem, kind = divmod(i * step % total, len(kinds))
        out[number] = f"{stems[stem]} {kinds[kind]}"
    return out


async def _names(pool: asyncpg.Pool, numbers: Iterable[str]) -> dict[str, str]:
    rows = await pool.fetch(
        "SELECT account_number, name FROM bank.holders WHERE account_number = ANY($1::text[])",
        list(set(numbers)),
    )
    return {r["account_number"]: r["name"] for r in rows}


async def of_accounts(
    pool: asyncpg.Pool | asyncpg.Connection, ids: Iterable[int]
) -> dict[int, str]:
    rows = await pool.fetch(
        """
        SELECT a.id, h.name FROM ledger.accounts a
        JOIN bank.holders h ON h.account_number = split_part(a.external_ref, ':', 2)
        WHERE a.id = ANY($1::bigint[])
        """,
        list(set(ids)),
    )
    return {r["id"]: r["name"] for r in rows}


async def to_numbers(pool: asyncpg.Pool, question: str) -> str:
    """Swaps names in a question for the account numbers the agent knows."""
    words = list(_WORD.finditer(question))
    pairs = [
        (a.start(), b.end(), f"{a[0]} {b[0]}".lower())
        for a, b in pairwise(words)
        if question[a.end() : b.start()].isspace()
    ]
    rows = await pool.fetch(
        "SELECT lower(name) AS name, account_number FROM bank.holders"
        " WHERE lower(name) = ANY($1::text[])",
        [name for _, _, name in pairs],
    )
    known = {r["name"]: r["account_number"] for r in rows}
    for start, end, name in reversed(pairs):
        if number := known.get(name):
            before = question[:start]
            # "number" matters: without it the agent has read these as account ids.
            word = "number " if before.rstrip().lower().endswith("account") else "account number "
            question = before + word + number + question[end:]
    return question


async def in_reply(pool: asyncpg.Pool, reply: dict[str, Any]) -> dict[str, Any]:
    """Swaps account numbers and ids in an answer for names."""
    ids_in = [i for i, c in enumerate(reply["columns"]) if c.endswith("account_id")]
    ids = {r[i] for r in reply["rows"] for i in ids_in if isinstance(r[i], int)}
    by_id = await of_accounts(pool, ids) if ids else {}
    texts = [reply["answer"] or "", *(v for r in reply["rows"] for v in r if isinstance(v, str))]
    by_number = await _names(pool, _NUMBER.findall(" ".join(texts)))

    def named(text: str) -> str:
        text = re.sub(_LABEL + r"\b([0-9A-F]{9})\b", lambda m: by_number.get(m[1], m[0]), text)
        # Not part of an amount or a longer number.
        return re.sub(
            _LABEL + r"(?<![\d.,])(\d{4,})(?!\d|[.,]\d)", lambda m: by_id.get(int(m[1]), m[0]), text
        )

    def cell(column: int, value: Any) -> Any:
        if column in ids_in:
            return by_id.get(value, value)
        return _NUMBER.sub(lambda m: by_number.get(m[0], m[0]), value) if isinstance(
            value, str
        ) else value  # fmt: skip

    return {
        **reply,
        "answer": named(reply["answer"]) if reply["answer"] else reply["answer"],
        "rows": [[cell(i, v) for i, v in enumerate(r)] for r in reply["rows"]],
    }


async def in_statement(pool: asyncpg.Pool, statement: dict[str, Any]) -> dict[str, Any]:
    """Adds the account holder, and who each payment was with."""
    account = statement["account_id"]
    entries = [r["entry_id"] for r in statement["results"] if r["entry_id"]]
    others = await pool.fetch(
        """
        SELECT DISTINCT ON (p.entry_id) p.entry_id, p.account_id
        FROM ledger.journal_entries e
        JOIN ledger.postings p ON p.entry_id = e.id AND p.effective_at = e.effective_at
        JOIN ledger.accounts a ON a.id = p.account_id AND a.type <> 'equity'
        WHERE e.id = ANY($1::bigint[]) AND p.account_id <> $2
        ORDER BY p.entry_id, p.id
        """,
        entries,
        account,
    )
    by_entry = {r["entry_id"]: r["account_id"] for r in others}
    holders = await of_accounts(pool, [account, *by_entry.values()])
    written = await _names(
        pool, _NUMBER.findall(" ".join(r["description"] or "" for r in statement["results"]))
    )

    def party(r: dict[str, Any]) -> str | None:
        if name := holders.get(by_entry.get(r["entry_id"], 0)):
            return name
        found = _NUMBER.search(r["description"] or "")
        return written.get(found[0]) if found else None

    return {
        **statement,
        "holder": holders.get(account),
        "results": [{**r, "party": party(r)} for r in statement["results"]],
    }
