"""How concurrent writes are kept safe, and how conflicts are retried."""

import random
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

import asyncpg


class Strategy(StrEnum):
    # READ COMMITTED; balance rows locked FOR UPDATE in account-id order.
    LOCKING = "locking"
    # SERIALIZABLE; no explicit locks, Postgres aborts conflicting transactions.
    SERIALIZABLE = "serializable"
    # READ COMMITTED; no locks on read, updates require an unchanged version.
    OPTIMISTIC = "optimistic"


class VersionConflict(Exception):
    """An optimistic balance update lost a race."""


RETRY_REASONS: dict[type[Exception], str] = {
    asyncpg.SerializationError: "serialization",
    asyncpg.DeadlockDetectedError: "deadlock",
    VersionConflict: "version",
}
RETRYABLE = tuple(RETRY_REASONS)


def retry_reason(exc: BaseException) -> str:
    return next(name for cls, name in RETRY_REASONS.items() if isinstance(exc, cls))


@dataclass(frozen=True)
class Policy:
    strategy: Strategy = Strategy.LOCKING
    max_attempts: int = 5
    backoff_base_s: float = 0.002
    backoff_cap_s: float = 0.05

    @property
    def isolation(self) -> Literal["serializable", "read_committed"]:
        return "serializable" if self.strategy is Strategy.SERIALIZABLE else "read_committed"

    def backoff(self, attempt: int) -> float:
        """Full jitter: uniform in [0, min(cap, base * 2**attempt)]."""
        ceiling = min(self.backoff_cap_s, self.backoff_base_s * 2**attempt)
        return random.uniform(0, ceiling)  # noqa: S311 - jitter, not security
