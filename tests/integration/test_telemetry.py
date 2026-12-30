"""One request id and one trace id link the response, the logs, the spans and the audit log."""

import json
import logging
import subprocess
import sys
from collections.abc import Iterator

import asyncpg
import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ledgerline import telemetry
from ledgerline.agent.llm import TracedLLM
from ledgerline.api.app import Agent, create_app
from tests.integration.helpers import account, new_key, transfer
from tests.integration.test_agent import Scripted, sql

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def exporter() -> InMemorySpanExporter:
    # Can only be set once per process, and an earlier test may have started the app.
    out = InMemorySpanExporter()
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    provider.add_span_processor(SimpleSpanProcessor(out))
    return out


@pytest.fixture
def spans(exporter: InMemorySpanExporter) -> Iterator[InMemorySpanExporter]:
    exporter.clear()
    yield exporter
    exporter.clear()


@pytest.fixture
def logged() -> Iterator[list[dict[str, object]]]:
    lines: list[dict[str, object]] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(json.loads(telemetry.JsonFormatter().format(record)))

    handler = Keep()
    telemetry.log.addHandler(handler)
    telemetry.log.setLevel(logging.INFO)
    yield lines
    telemetry.log.removeHandler(handler)


@pytest.fixture
async def app_client(
    pool: asyncpg.Pool, agent_pool: asyncpg.Pool, clean: None, spans: InMemorySpanExporter
) -> httpx.AsyncClient:
    llm = TracedLLM(Scripted(sql("DROP TABLE x"), sql("SELECT account_id FROM accounts"), "None."))
    app = create_app(pool=pool, agent_tools=Agent(llm, agent_pool))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_a_transfer_can_be_followed(
    app_client: httpx.AsyncClient, pool: asyncpg.Pool, logged: list[dict[str, object]]
) -> None:
    a = await account(app_client, "a", allow_negative=True)
    b = await account(app_client, "b")
    r = await app_client.post(
        "/transfers",
        json={"from_account_id": a, "to_account_id": b, "amount": 5, "currency": "USD"},
        headers={"Idempotency-Key": new_key(), "X-Request-ID": "my-request-1"},
    )
    assert r.headers["x-request-id"] == "my-request-1"
    rows = await pool.fetch(
        "SELECT action FROM ledger.audit_log WHERE trace_id = $1", r.headers["x-trace-id"]
    )
    assert [x["action"] for x in rows] == ["transfer"]
    line = logged[-1]
    assert (line["request_id"], line["trace_id"]) == ("my-request-1", r.headers["x-trace-id"])
    assert (line["route"], line["status"], line["method"]) == ("/transfers", 201, "POST")


async def test_unsafe_request_ids_are_replaced(app_client: httpx.AsyncClient) -> None:
    for bad in ("x", 'a"b{}\\ncdefgh', "a" * 65):
        r = await app_client.get("/accounts/1/balance", headers={"X-Request-ID": bad})
        assert r.headers["x-request-id"] != bad


async def test_question_trace(
    app_client: httpx.AsyncClient, pool: asyncpg.Pool, spans: InMemorySpanExporter
) -> None:
    r = await app_client.post("/agent/ask", json={"question": "Which secret accounts exist?"})
    assert r.json()["outcome"] == "answered"
    trace_id = r.headers["x-trace-id"]
    mine = [
        s for s in spans.get_finished_spans()
        if trace.format_trace_id(s.get_span_context().trace_id) == trace_id  # type: ignore[union-attr]
    ]  # fmt: skip
    names = [s.name for s in mine]
    assert names == [
        "chat scripted", "agent.query", "chat scripted", "agent.query", "chat scripted",
        "agent.ask", "POST /agent/ask",
    ]  # fmt: skip
    guards = [
        s.attributes["ledgerline.guard"] for s in mine if s.attributes and s.name == "agent.query"
    ]
    assert guards == ["blocked", "passed"]
    assert mine[0].attributes
    assert mine[0].attributes["gen_ai.usage.input_tokens"] == 10
    # What people ask never leaves in a trace.
    assert "secret" not in " ".join(s.to_json() for s in mine)
    saved = await pool.fetchrow("SELECT trace_id FROM ledger.agent_runs")
    assert saved is not None
    assert saved["trace_id"] == trace_id


async def test_metrics(app_client: httpx.AsyncClient, logged: list[dict[str, object]]) -> None:
    assert (await app_client.get("/health")).json() == {"status": "ok"}
    assert logged == []
    await account(app_client, "a", allow_negative=True)
    await app_client.get("/accounts/1/balance")
    await app_client.get("/accounts/2/balance")
    await app_client.get("/nowhere/7")
    text = (await app_client.get("/metrics")).text
    labels = 'method="GET",route="/accounts/{account_id}/balance"'
    assert f'ledgerline_request_seconds_count{{{labels},status="200"}}' in text
    assert f'ledgerline_request_seconds_count{{{labels},status="404"}}' in text
    assert 'route="unmatched"' in text
    assert "/nowhere" not in text
    assert "/health" not in text


async def test_a_crash_is_logged_and_counted(
    pool: asyncpg.Pool, logged: list[dict[str, object]]
) -> None:
    app = create_app(pool=pool)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("broken")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.get("/boom")).status_code == 500
    assert "RuntimeError: broken" in str(logged[0]["exception"])
    assert logged[1]["status"] == 500


async def test_every_write_is_audited(app_client: httpx.AsyncClient, pool: asyncpg.Pool) -> None:
    """A new POST route fails here until it is added, with proof that it leaves an audit row."""
    a = await account(app_client, "a", allow_negative=True)
    b = await account(app_client, "b")
    entry = (await transfer(app_client, a, b, 100)).json()["entry_id"]
    await app_client.post("/agent/ask", json={"question": "warm-up"})
    app = app_client._transport.app  # type: ignore[attr-defined]
    app.state.agent.llm = Scripted(
        sql("SELECT account_id FROM accounts"), "None.", "x", "x", "x", "x"
    )
    leg = {"account_id": a, "direction": "debit", "amount": 5}
    calls = {
        "/accounts": {"external_ref": "c", "type": "asset", "currency": "USD"},
        "/transfers": {"from_account_id": a, "to_account_id": b, "amount": 5, "currency": "USD"},
        "/entries": {
            "currency": "USD", "legs": [leg, {**leg, "account_id": b, "direction": "credit"}],
        },
        f"/entries/{entry}/reversals": {},
        "/reconciliations": {
            "account_id": a, "period_from": "2022-09-01", "period_to": "2022-09-02", "lines": [],
        },
        "/agent/ask": {"question": "Which accounts?"},
        "/agent/investigate": {"account_id": a},
        "/agent/reconciliations/1/suggest": {},
        "/agent/notes/1/decision": {"approve": True, "reviewer": "sam"},
    }  # fmt: skip
    await pool.execute(
        "INSERT INTO ledger.agent_runs (kind, input, outcome, attempts, latency_ms, input_tokens,"
        " output_tokens) VALUES ('investigate', '1', 'answered', 1, 1, 0, 0)"
    )
    await pool.execute(
        "WITH c AS (INSERT INTO ledger.cases (seed_account_id, run_id)"
        " SELECT $1, max(id) FROM ledger.agent_runs RETURNING id)"
        " INSERT INTO ledger.case_notes (case_id, body, cited_run_ids)"
        " SELECT id, '{}', '{}' FROM c",
        a,
    )
    seen = set()
    for path, body in calls.items():
        r = await app_client.post(path, json=body, headers={"Idempotency-Key": new_key()})
        assert r.status_code in (200, 201), (path, r.text)
        assert await pool.fetchval(
            "SELECT count(*) FROM ledger.audit_log WHERE trace_id = $1", r.headers["x-trace-id"]
        ), path
        seen.add(path.replace(str(entry), "{entry_id}") if "reversals" in path else path)

    app.state.practice = pool
    opened = await app_client.post("/bank/visitors")
    bank = opened.json()
    first, second = (c["accounts"][0]["id"] for c in bank["customers"][:2])
    lone = await app_client.post(
        "/bank/customers",
        json={"name": "Zed", "kind": "personal"},
        headers={"X-Visitor": bank["token"], "Idempotency-Key": new_key()},
    )
    zed = f"/bank/customers/{lone.json()['customer_id']}"
    replies = {"/bank/visitors": opened, "/bank/customers": lone}
    for path, body in {
        f"{zed}/savings": {},
        f"{zed}/remove": {},
        f"{zed}/restore": {},
        "/bank/payments": {"from_account_id": first, "to_account_id": second, "amount": 5},
        "/bank/decisions": {"account_id": a, "decision": "fine"},
    }.items():
        headers = {"X-Visitor": bank["token"], "Idempotency-Key": new_key()}
        replies[path] = await app_client.post(path, json=body, headers=headers)
    headers = {"X-Visitor": bank["token"], "Idempotency-Key": new_key()}
    large = {"from_account_id": first, "to_account_id": second, "amount": bank["hold_from"]}
    assert (await app_client.post("/bank/payments", json=large, headers=headers)).json()["held"]
    hold = await pool.fetchval("SELECT id FROM bank.holds")
    replies["/bank/holds"] = await app_client.post(
        f"/bank/holds/{hold}", json={"decision": "approve"}, headers=headers
    )
    for path, r in replies.items():
        assert r.status_code in (200, 201), (path, r.text)
        assert await pool.fetchval(
            "SELECT count(*) FROM ledger.audit_log WHERE trace_id = $1", r.headers["x-trace-id"]
        ), path
        seen.add(path)
    paths = {p for p, item in app.openapi()["paths"].items() for m in item if m != "get"}
    assert len(seen) == len(paths), paths


@pytest.mark.parametrize("key", ["http.target", "url.path"])
def test_agent_requests_are_always_traced(key: str) -> None:
    def kept(percent: int, path: str) -> int:
        provider = TracerProvider(sampler=telemetry.AgentsAlways(percent))
        tracer = provider.get_tracer("t")
        spans = [tracer.start_span("x", attributes={key: path}) for _ in range(1_000)]
        return sum(s.get_span_context().trace_flags.sampled for s in spans)

    assert kept(0, "/agent/ask") == 1_000
    assert kept(0, "/transfers") == 0
    assert 50 < kept(10, "/transfers") < 170


def test_setup_sends_spans_and_keeps_errors_private() -> None:
    """In its own process, because setup changes global state."""
    code = """
import asyncio, json, threading, http.server
got = []
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        got.append((self.path, self.rfile.read(int(self.headers['content-length']))))
        self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
srv = http.server.HTTPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
from opentelemetry import trace
import sentry_sdk
from ledgerline import telemetry
telemetry.setup(otlp_endpoint=f'http://127.0.0.1:{srv.server_port}', sample_percent=100,
                sentry_dsn=f'http://key@127.0.0.1:{srv.server_port}/1')
with telemetry.tracer.start_as_current_span('hello-span'):
    secret = 'hunter2'
    try:
        raise RuntimeError('broken')
    except RuntimeError:
        telemetry.report('request failed')
trace.get_tracer_provider().shutdown()
sentry_sdk.flush(5)
import gzip
def text(b):
    return (gzip.decompress(b) if b[:2] == b'\\x1f\\x8b' else b).decode('latin-1')
spans = [text(b) for p, b in got if p == '/v1/traces']
errors = [text(b) for p, b in got if 'envelope' in p]
assert any('hello-span' in s for s in spans), [p for p, _ in got]
assert any('RuntimeError' in e for e in errors), [p for p, _ in got]
# Source lines may be sent, variable values may not.
assert not any('"vars"' in e for e in errors)
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    line = json.loads(done.stdout.splitlines()[0])
    assert line["event"] == "request failed"
    assert line["trace_id"]
