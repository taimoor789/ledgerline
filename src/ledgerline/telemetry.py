"""Traces, metrics, logs and error reports. Nothing here may hold money amounts, memos, questions
or prompts, except the text of SQL statements in traces."""

import contextvars
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from functools import wraps
from typing import Any

import sentry_sdk
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_ON,
    ParentBased,
    Sampler,
    SamplingResult,
    TraceIdRatioBased,
)
from opentelemetry.trace import Link, SpanKind, TraceState
from opentelemetry.util.types import Attributes
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.multiprocess import MultiProcessCollector
from starlette.types import ASGIApp, Message, Receive, Scope, Send

tracer = trace.get_tracer("ledgerline")
log = logging.getLogger("ledgerline")
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_OK_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")

REQUESTS = Histogram(
    "ledgerline_request_seconds",
    "Time to answer, by route",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
RETRIES = Counter("ledgerline_write_retries", "Writes redone after a conflict", ["reason"])
GAVE_UP = Counter("ledgerline_write_gave_up", "Writes refused after too many conflicts")
LLM_CALLS = Counter("ledgerline_llm_calls", "LLM calls", ["result"])
LLM_COST = Counter("ledgerline_llm_cost_micro_usd", "LLM cost in millionths of a dollar")


class AgentsAlways(Sampler):
    """Every agent request, and a share of the rest: tracing them all halves transfer throughput."""

    def __init__(self, percent: int) -> None:
        self._rest = TraceIdRatioBased(percent / 100)

    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        a = attributes or {}
        path = str(a.get("url.path") or a.get("http.target") or "")
        pick = ALWAYS_ON if path.startswith("/agent/") else self._rest
        return pick.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state
        )

    def get_description(self) -> str:
        return f"AgentsAlways({self._rest.get_description()})"


def setup(*, otlp_endpoint: str | None, sample_percent: int, sentry_dsn: str | None) -> None:
    """Once per process. Without an endpoint, trace ids still exist but nothing is sent."""
    provider = TracerProvider(
        resource=Resource.create({"service.name": "ledgerline"}),
        sampler=ParentBased(AgentsAlways(sample_percent)),
    )
    if otlp_endpoint:
        exporter = OTLPSpanExporter(endpoint=f"{otlp_endpoint.rstrip('/')}/v1/traces")
        provider.add_span_processor(BatchSpanProcessor(exporter))
        AsyncPGInstrumentor().instrument(  # type: ignore[no-untyped-call]
            tracer_provider=provider
        )
    trace.set_tracer_provider(provider)
    if sentry_dsn:
        sentry_sdk.init(
            dsn=sentry_dsn,
            auto_enabling_integrations=False,
            trace_propagation_targets=[],
            max_request_body_size="never",
            # Sentry collects most of this by default.
            data_collection={
                "user_info": False,
                "http_bodies": [],
                "database_query_data": False,
                "stack_frame_variables": False,
            },
        )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    log.handlers, log.propagate = [handler], False
    log.setLevel(logging.INFO)


def step[**P, R](name: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Wrap an async function in a span."""

    def wrap(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(fn)
        async def inner(*args: P.args, **kwargs: P.kwargs) -> R:
            with tracer.start_as_current_span(name):
                return await fn(*args, **kwargs)

        return inner

    return wrap


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ctx = trace.get_current_span().get_span_context()
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
            "request_id": _request_id.get(),
            "trace_id": trace.format_trace_id(ctx.trace_id) if ctx.is_valid else None,
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def report(event: str) -> None:
    """Log the exception being handled, and send it to Sentry if that's set up."""
    log.exception(event)
    sentry_sdk.capture_exception()


def metrics() -> tuple[bytes, str]:
    registry = REGISTRY
    # Several workers share one port, so each writes to files and any of them can add them up.
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    return generate_latest(registry), CONTENT_TYPE_LATEST


class RequestMiddleware:
    """Gives every request an id, one log line and one timing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        # Only accept harmless ids: this ends up in logs.
        request_id = sent if _OK_ID.match(sent) else uuid.uuid4().hex
        token = _request_id.set(request_id)
        ctx = trace.get_current_span().get_span_context()
        status = 500
        began = time.perf_counter()

        async def reply(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                extra = [(b"x-request-id", request_id.encode())]
                if ctx.is_valid:
                    extra.append((b"x-trace-id", trace.format_trace_id(ctx.trace_id).encode()))
                message["headers"] = [*message["headers"], *extra]
            await send(message)

        try:
            await self.app(scope, receive, reply)
        except Exception:
            report("request failed")
            raise
        finally:
            seconds = time.perf_counter() - began
            # The template, not the path: ids in paths would make endless series.
            route = getattr(scope.get("route"), "path", "unmatched")
            if route not in ("/metrics", "/health"):
                REQUESTS.labels(scope["method"], route, str(status)).observe(seconds)
                fields = {
                    "method": scope["method"],
                    "route": route,
                    "status": status,
                    "ms": round(seconds * 1000),
                }
                log.info("request", extra={"fields": fields})
            _request_id.reset(token)
