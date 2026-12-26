from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import asyncpg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from ledgerline import telemetry
from ledgerline.agent.budget import BudgetedLLM, DbBudget
from ledgerline.agent.claude import ClaudeLLM
from ledgerline.agent.llm import LLM, TracedLLM
from ledgerline.agent.ratelimit import Rates
from ledgerline.agent.runner import Limits
from ledgerline.api.routes import accounts, agent, entries, reconciliations, transfers
from ledgerline.config import Settings
from ledgerline.db import create_pool
from ledgerline.ledger.concurrency import Policy
from ledgerline.ledger.errors import LedgerError, RequestError


@dataclass
class Agent:
    """The LLM and the read-only pool it queries through."""

    llm: LLM
    pool: asyncpg.Pool
    limits: Limits = field(default_factory=Limits)
    schema: str | None = None
    rates: Rates = field(default_factory=Rates)
    # An investigation costs several times what a question does.
    investigate_rates: Rates = field(default_factory=lambda: Rates(2, 10, 5))


def create_app(
    settings: Settings | None = None,
    pool: asyncpg.Pool | None = None,
    agent_tools: Agent | None = None,
) -> FastAPI:
    """App factory. Pass `pool` to share one across tests; otherwise the lifespan owns it."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if pool is not None:
            yield
            return
        s = settings or Settings()
        telemetry.setup(
            otlp_endpoint=s.otlp_endpoint,
            sample_percent=s.trace_sample_percent,
            sentry_dsn=s.sentry_dsn,
        )
        app.state.client_id = s.client_id
        app.state.policy = _policy(s)
        app.state.pool = await create_pool(s.database_url, s.pool_min_size, s.pool_max_size)
        try:
            if app.state.agent is None:
                app.state.agent = await _agent(s, app.state.pool)
            yield
        finally:
            if agent_tools is None and app.state.agent is not None:
                await app.state.agent.pool.close()
            await app.state.pool.close()

    app = FastAPI(title="Ledgerline", lifespan=lifespan)
    app.state.agent = agent_tools
    if pool is not None:
        app.state.pool = pool
        app.state.client_id = settings.client_id if settings else "default"
        app.state.policy = _policy(settings) if settings else Policy()

    @app.exception_handler(RequestError)
    async def _request_error(_: Request, exc: RequestError) -> JSONResponse:
        return JSONResponse(exc.body(), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(LedgerError)
    async def _ledger_error(_: Request, exc: LedgerError) -> JSONResponse:
        return JSONResponse(exc.body(), status_code=exc.status)

    app.include_router(accounts.router)
    app.include_router(transfers.router)
    app.include_router(entries.router)
    app.include_router(agent.router)
    app.include_router(reconciliations.router)

    @app.get("/health", include_in_schema=False)
    async def _health() -> dict[str, str]:
        await app.state.pool.fetchval("SELECT 1")
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def _metrics() -> Response:
        body, kind = telemetry.metrics()
        return Response(body, media_type=kind)

    app.add_middleware(telemetry.RequestMiddleware)
    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="/metrics,/health", exclude_spans=["receive", "send"]
    )
    return app


def _policy(settings: Settings) -> Policy:
    return Policy(strategy=settings.transfer_strategy, max_attempts=settings.max_attempts)


async def _agent(s: Settings, pool: asyncpg.Pool) -> Agent | None:
    if not s.anthropic_api_key or not s.agent_database_url:
        return None
    claude = ClaudeLLM(s.anthropic_api_key.get_secret_value())
    budget = DbBudget(pool, s.llm_daily_budget_micro_usd, s.llm_total_budget_micro_usd)
    llm = TracedLLM(BudgetedLLM(claude, budget, claude.max_cost))
    # Two at a time per process, so questions can't starve transfers of database time.
    return Agent(llm, await create_pool(s.agent_database_url, 0, 2))
