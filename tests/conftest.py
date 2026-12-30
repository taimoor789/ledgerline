import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import asyncpg
import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from hypothesis import HealthCheck, settings
from testcontainers.community.postgres import PostgresContainer

from ledgerline.api.app import create_app
from ledgerline.config import Settings
from ledgerline.db import create_pool
from ledgerline.ledger.concurrency import Strategy

IMAGE = "pgvector/pgvector:0.8.7-pg18-trixie"
TABLES = (
    "ledger.accounts, ledger.journal_entries, ledger.postings, ledger.account_balances,"
    " ledger.idempotency_keys, ledger.audit_log, ledger.agent_runs, ledger.llm_spend,"
    " ledger.question_counts, ledger.cases, ledger.case_notes, ledger.bank_statements,"
    " ledger.bank_statement_lines, ledger.recon_results, ledger.recon_notes,"
    " ledger.outbox_events, ledger.saved_answers, reporting.seen_events, reporting.daily_activity,"
    " bank.visitors, bank.customers, bank.customer_accounts, bank.outside_accounts,"
    " bank.decisions, bank.holds, bank.holders,"
    " ingest.files, ingest.aml_transactions, ingest.opening_balances"
)

settings.register_profile("ci", max_examples=50, stateful_step_count=30, deadline=None)
settings.register_profile("dev", max_examples=200, stateful_step_count=30, deadline=None)
settings.register_profile(
    "nightly",
    max_examples=1000,
    stateful_step_count=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@dataclass(frozen=True)
class Db:
    host: str
    port: int

    def url(
        self, user: str = "postgres", password: str = "postgres", db: str = "ledgerline"
    ) -> str:
        return f"postgresql://{user}:{password}@{self.host}:{self.port}/{db}"

    @property
    def admin(self) -> str:
        return self.url()

    @property
    def writer(self) -> str:
        return self.url("ledger_api", "ledger_api")

    @property
    def events(self) -> str:
        return self.url("ledger_events", "ledger_events")

    @property
    def agent(self) -> str:
        return self.url("ledger_agent", "ledger_agent")


def migrate(url: str, revision: str = "head", down: bool = False) -> None:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    if down:
        command.downgrade(cfg, revision)
    else:
        command.upgrade(cfg, revision)


@pytest.fixture(scope="session")
def db() -> Iterator[Db]:
    with PostgresContainer(
        IMAGE, username="postgres", password="postgres", dbname="ledgerline", driver=None
    ) as pg:
        d = Db(pg.get_container_host_ip(), int(pg.get_exposed_port(5432)))
        migrate(d.admin)
        with psycopg.connect(d.admin, autocommit=True) as conn:
            conn.execute("CREATE ROLE ledger_api LOGIN PASSWORD 'ledger_api' IN ROLE ledger_writer")
            conn.execute(
                "CREATE ROLE ledger_agent LOGIN PASSWORD 'ledger_agent' IN ROLE agent_reader"
            )
            conn.execute(
                "CREATE ROLE ledger_events LOGIN PASSWORD 'ledger_events' IN ROLE event_worker"
            )
            # Fast deadlock detection, so a broken lock order fails tests quickly.
            conn.execute("ALTER SYSTEM SET deadlock_timeout = '50ms'")
            conn.execute("SELECT pg_reload_conf()")
        yield d


def truncate_sql() -> str:
    return f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"


@pytest.fixture(scope="session")
async def admin(db: Db) -> AsyncIterator[asyncpg.Pool]:
    pool = await create_pool(db.admin, 1, 2)
    yield pool
    await pool.close()


@pytest.fixture(scope="session")
async def pool(db: Db) -> AsyncIterator[asyncpg.Pool]:
    p = await create_pool(db.writer, 1, 60)
    yield p
    await p.close()


@pytest.fixture(scope="session")
async def agent_pool(db: Db) -> AsyncIterator[asyncpg.Pool]:
    p = await create_pool(db.agent, 1, 4)
    yield p
    await p.close()


@pytest.fixture(scope="session")
async def events_pool(db: Db) -> AsyncIterator[asyncpg.Pool]:
    p = await create_pool(db.events, 1, 4)
    yield p
    await p.close()


@pytest.fixture
async def clean(admin: asyncpg.Pool) -> None:
    await admin.execute(truncate_sql())


def app_settings(strategy: Strategy, max_attempts: int = 100) -> Settings:
    # Generous attempts make concurrent outcomes deterministic; exhaustion is tested apart.
    return Settings(database_url="unused", transfer_strategy=strategy, max_attempts=max_attempts)


@pytest.fixture(params=list(Strategy), ids=[s.value for s in Strategy])
def strategy(request: pytest.FixtureRequest) -> Strategy:
    s: Strategy = request.param
    return s


@pytest.fixture
async def client(
    pool: asyncpg.Pool, clean: None, strategy: Strategy
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(app_settings(strategy), pool=pool)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
