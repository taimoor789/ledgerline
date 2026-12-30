"""The public site can't touch the main ledger, and a visitor can't pick their own address."""

from collections.abc import Iterator
from hashlib import sha256
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from starlette.types import Receive, Scope, Send

from ledgerline.api.access import AccessMiddleware, client_ip, is_public
from ledgerline.api.app import create_app
from ledgerline.config import Settings

ALLOWED = {
    ("GET", "/accounts/{account_id}/balance"),
    ("GET", "/accounts/{account_id}/statement"),
    ("GET", "/accounts/{account_id}/activity"),
    ("GET", "/accounts/{account_id}/counterparties"),
    ("GET", "/reconciliations/{statement_id}"),
    ("GET", "/agent/cases/{case_id}"),
    ("POST", "/agent/ask"),
    ("POST", "/agent/investigate"),
    ("GET", "/bank"),
    ("GET", "/bank/customers/{customer_id}/payments"),
    ("POST", "/bank/visitors"),
    ("POST", "/bank/customers"),
    ("POST", "/bank/customers/{customer_id}/savings"),
    ("POST", "/bank/customers/{customer_id}/remove"),
    ("POST", "/bank/customers/{customer_id}/restore"),
    ("POST", "/bank/payments"),
    ("POST", "/bank/decisions"),
    ("POST", "/bank/holds/{hold_id}"),
    ("GET", "/health"),
}


def operations(app: FastAPI) -> Iterator[tuple[str, str]]:
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            yield method.upper(), path
    yield "GET", "/health"
    yield "GET", "/metrics"


def test_exactly_these_endpoints_are_public() -> None:
    ops = set(operations(create_app(Settings(database_url="unused"))))
    assert ops > ALLOWED
    for method, path in ops:
        real = "/".join("7" if part.startswith("{") else part for part in path.split("/"))
        assert is_public(method, real) == ((method, path) in ALLOWED), (method, path)


@pytest.mark.parametrize(
    "path",
    ["/transfers", "/health/", "/agent/ask/", "//agent/ask", "/accounts/1/balance\n", "/docs"],
)
def test_near_misses_are_closed(path: str) -> None:
    assert not is_public("POST", path)
    assert not is_public("GET", path)


async def _ok(scope: Scope, receive: Receive, send: Send) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"reached"})


async def _call(
    method: str, path: str, *, public: bool = False, key: str | None = None, sent: str | None = None
) -> int:
    app = AccessMiddleware(_ok, public, sha256(key.encode()).hexdigest() if key else None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        headers = {"Authorization": sent} if sent else {}
        return (await c.request(method, path, headers=headers)).status_code


async def test_public_demo_refuses_everything_else_even_with_the_key() -> None:
    assert await _call("POST", "/agent/ask", public=True) == 200
    assert await _call("POST", "/transfers", public=True) == 403
    assert await _call("POST", "/transfers", public=True, key="k", sent="Bearer k") == 403
    assert await _call("GET", "/metrics", public=True) == 403
    assert await _call("POST", "/agent/notes/1/decision", public=True) == 403


async def test_a_key_guards_writes_and_metrics() -> None:
    assert await _call("POST", "/transfers", key="secret") == 401
    assert await _call("POST", "/transfers", key="secret", sent="Bearer wrong") == 401
    assert await _call("POST", "/transfers", key="secret", sent="secret") == 401
    assert await _call("POST", "/transfers", key="secret", sent="Bearer secret") == 200
    assert await _call("GET", "/metrics", key="secret") == 401
    assert await _call("GET", "/accounts/1/balance", key="secret") == 200
    assert await _call("POST", "/transfers") == 200


def _scope(*forwarded: str) -> dict[str, Any]:
    headers = [(b"x-forwarded-for", f.encode()) for f in forwarded]
    return {"type": "http", "headers": headers, "client": ("10.0.0.1", 1234)}


def test_a_made_up_address_is_ignored() -> None:
    # The visitor sent 1.1.1.1; the proxy added the address it really saw.
    assert client_ip(_scope("1.1.1.1, 203.0.113.9"), 1) == "203.0.113.9"
    assert client_ip(_scope("1.1.1.1", "203.0.113.9"), 1) == "203.0.113.9"
    assert client_ip(_scope("1.1.1.1, 203.0.113.9, 10.0.0.2"), 2) == "203.0.113.9"
    assert client_ip(_scope("1.1.1.1"), 0) == "10.0.0.1"
    assert client_ip(_scope(), 1) is None


def test_the_hosts_own_header_wins() -> None:
    scope = _scope("1.1.1.1, 10.0.0.2")
    assert client_ip(scope, 1, "CF-Connecting-IP") is None
    scope["headers"].append((b"cf-connecting-ip", b"203.0.113.9"))
    assert client_ip(scope, 1, "CF-Connecting-IP") == "203.0.113.9"
    # Two of them means someone added one, so trust neither.
    scope["headers"].append((b"cf-connecting-ip", b"1.1.1.1"))
    assert client_ip(scope, 1, "CF-Connecting-IP") is None


async def test_other_websites_cannot_call_the_api() -> None:
    settings = Settings(
        database_url="unused", public_demo=True, web_origins="https://ledgerline.example"
    )
    transport = httpx.ASGITransport(app=create_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        ask = {"Access-Control-Request-Method": "POST"}
        ours = await c.options(
            "/agent/ask", headers={"Origin": "https://ledgerline.example", **ask}
        )
        other = await c.options("/agent/ask", headers={"Origin": "https://evil.example", **ask})
        refused = await c.post("/transfers", headers={"Origin": "https://ledgerline.example"})
    assert ours.headers["access-control-allow-origin"] == "https://ledgerline.example"
    assert "access-control-allow-origin" not in other.headers
    # Refusals carry the header too, or the page can't read why.
    assert refused.status_code == 403
    assert refused.headers["access-control-allow-origin"] == "https://ledgerline.example"
