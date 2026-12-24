import json
from dataclasses import dataclass
from pathlib import Path

GOLD = Path(__file__).parent / "nl2sql_gold.jsonl"


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    sql: str | None  # None: the right answer is to refuse
    ordered: bool
    difficulty: str
    tags: tuple[str, ...]


def load(path: Path = GOLD) -> list[Case]:
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [Case(**{**r, "tags": tuple(r["tags"])}) for r in rows]
