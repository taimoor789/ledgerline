"""Who may call what. Runs before routing, so a new endpoint is closed until it's listed."""

import hashlib
import hmac
import re

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# The public demo: reads, two agent calls with their own limits and budget, and each visitor's
# practice bank, which is a separate database with its own limits.
PUBLIC = tuple(
    (method, re.compile(path))
    for method, path in (
        ("GET", r"/health"),
        ("GET", r"/accounts/[0-9]+/(balance|statement|activity|counterparties)"),
        ("GET", r"/reconciliations/[0-9]+"),
        ("GET", r"/agent/cases/[0-9]+"),
        ("POST", r"/agent/ask"),
        ("POST", r"/agent/investigate"),
        ("GET", r"/bank"),
        ("GET", r"/bank/customers/[0-9]+/payments"),
        ("POST", r"/bank/(visitors|customers|payments|decisions)"),
        ("POST", r"/bank/holds/[0-9]+"),
        ("POST", r"/bank/customers/[0-9]+/(savings|remove|restore)"),
    )
)


def visitor_ip(request: Request) -> str | None:
    state = request.app.state
    return client_ip(request.scope, state.trusted_proxies, state.client_ip_header)


def is_public(method: str, path: str) -> bool:
    return any(method == m and p.fullmatch(path) for m, p in PUBLIC)


def client_ip(scope: Scope, proxies: int, header: str | None = None) -> str | None:
    """The visitor's address, `proxies` hops back.

    Each proxy adds the address it saw to the end of X-Forwarded-For. Anything further left was
    sent by the visitor and can be made up. A `header` the host overwrites itself wins over that.
    """
    if header:
        found = [v for k, v in scope["headers"] if k == header.lower().encode()]
        return found[0].decode("latin-1").strip() if len(found) == 1 else None
    if proxies:
        sent = b",".join(v for k, v in scope["headers"] if k == b"x-forwarded-for")
        hops = [h.strip() for h in sent.decode("latin-1").split(",") if h.strip()]
        return hops[-proxies] if len(hops) >= proxies else None
    client = scope.get("client")
    return client[0] if client else None


class AccessMiddleware:
    """`public_demo` allows only the list above. Otherwise, a key guards writes and /metrics."""

    def __init__(self, app: ASGIApp, public_demo: bool, api_key_sha256: str | None) -> None:
        self.app = app
        self.public_demo = public_demo
        self.key_hash = api_key_sha256.lower() if api_key_sha256 else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (refusal := self._refuse(scope)):
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _refuse(self, scope: Scope) -> JSONResponse | None:
        method, path = scope["method"], scope["path"]
        if self.public_demo:
            if is_public(method, path):
                return None
            return _error(403, "read_only", "the public demo can't do this")
        if self.key_hash is None or (method in ("GET", "HEAD") and path != "/metrics"):
            return None
        sent = dict(scope["headers"]).get(b"authorization", b"")
        scheme, _, key = sent.partition(b" ")
        if scheme.lower() == b"bearer" and hmac.compare_digest(
            hashlib.sha256(key.strip()).hexdigest(), self.key_hash
        ):
            return None
        return _error(401, "unauthorized", "send Authorization: Bearer <api key>")


def _error(status: int, code: str, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": {"code": code, "message": message}}, status, headers)
