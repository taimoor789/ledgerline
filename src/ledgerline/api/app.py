from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import asyncpg
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from ledgerline import telemetry
from ledgerline.agent.budget import BudgetedLLM, DbBudget
from ledgerline.agent.claude import ClaudeLLM
from ledgerline.agent.llm import LLM, TracedLLM
from ledgerline.agent.ratelimit import Rates
from ledgerline.agent.runner import Limits
from ledgerline.api.access import AccessMiddleware
from ledgerline.api.routes import accounts, agent, bank, entries, reconciliations, transfers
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
    investigate_rates: Rates = field(default_factory=lambda: Rates(5, 10, 10))


def create_app(
    settings: Settings | None = None,
    pool: asyncpg.Pool | None = None,
    agent_tools: Agent | None = None,
    practice: asyncpg.Pool | None = None,
) -> FastAPI:
    """App factory. Pass `pool` to share one across tests; otherwise the lifespan owns it."""

    # Without a shared pool the environment decides, and a missing setting stops the start.
    config = settings or (Settings() if pool is None else None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if pool is not None:
            yield
            return
        s = config
        assert s is not None
        telemetry.setup(
            otlp_endpoint=s.otlp_endpoint,
            sample_percent=s.trace_sample_percent,
            sentry_dsn=s.sentry_dsn,
        )
        app.state.client_id = s.client_id
        app.state.policy = _policy(s)
        app.state.pool = await create_pool(s.database_url, s.pool_min_size, s.pool_max_size)
        if s.practice_database_url:
            app.state.practice = await create_pool(s.practice_database_url, 0, 5)
        try:
            if app.state.agent is None:
                app.state.agent = await _agent(s, app.state.pool)
            yield
        finally:
            if agent_tools is None and app.state.agent is not None:
                await app.state.agent.pool.close()
            if app.state.practice is not None and practice is None:
                await app.state.practice.close()
            await app.state.pool.close()

    app = FastAPI(title="Ledgerline", lifespan=lifespan)
    app.state.agent = agent_tools
    app.state.practice = practice
    app.state.practice_max_mb = config.practice_max_mb if config else 300
    app.state.practice_full = False
    app.state.practice_checked = float("-inf")
    app.state.reuse_answers = bool(config and config.public_demo)
    app.state.trusted_proxies = config.trusted_proxies if config else 0
    app.state.client_ip_header = config.client_ip_header if config else None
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
    app.include_router(bank.router)

    @app.get("/health", include_in_schema=False)
    async def _health() -> dict[str, str]:
        await app.state.pool.fetchval("SELECT 1")
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def _metrics() -> Response:
        body, kind = telemetry.metrics()
        return Response(body, media_type=kind)

    if config:
        app.add_middleware(
            AccessMiddleware, public_demo=config.public_demo, api_key_sha256=config.api_key_sha256
        )
        if origins := [o.strip() for o in config.web_origins.split(",") if o.strip()]:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=origins,
                allow_methods=["GET", "POST"],
                allow_headers=["content-type", "idempotency-key", "x-visitor"],
                expose_headers=["Retry-After", "X-Trace-ID"],
            )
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
