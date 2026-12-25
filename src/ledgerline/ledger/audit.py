"""The append-only record of who did what. Rows commit with the change they describe."""

from typing import Any

from opentelemetry import trace

from ledgerline.db import Conn


def trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return trace.format_trace_id(ctx.trace_id) if ctx.is_valid else None


async def record(conn: Conn, actor: str, action: str, target: str, payload: Any) -> None:
    await conn.execute(
        "INSERT INTO ledger.audit_log (actor, action, target, payload, trace_id)"
        " VALUES ($1, $2, $3, $4, $5)",
        actor,
        action,
        target,
        payload,
        trace_id(),
    )
