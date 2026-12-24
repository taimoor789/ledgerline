"""Saves investigations as proposed case notes. Only a person can approve one."""

import json
from typing import Any

import asyncpg

from ledgerline.agent.investigate import Investigated
from ledgerline.db import Conn
from ledgerline.ledger.errors import RequestError


async def save(pool: asyncpg.Pool, model: str | None, r: Investigated) -> dict[str, Any]:
    """The run, its lookups and any proposed note, all or nothing."""
    async with pool.acquire() as conn, conn.transaction():
        run_id: int = await conn.fetchval(
            """
            INSERT INTO ledger.agent_runs (kind, input, outcome, error, row_count, attempts, model,
              latency_ms, input_tokens, output_tokens, cost_micro_usd)
            VALUES ('investigate', $1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            RETURNING id
            """,
            str(r.seed), r.outcome, r.error, len(r.candidates), r.llm_calls, model, r.latency_ms,
            r.input_tokens, r.output_tokens, r.cost_micro_usd,
        )  # fmt: skip
        ids = {}
        for q in r.lookups:
            ids[q.id] = await conn.fetchval(
                """
                INSERT INTO ledger.agent_runs (kind, parent_id, input, outcome, row_count, attempts,
                  latency_ms, input_tokens, output_tokens)
                VALUES ('tool', $1, $2, 'answered', $3, 1, $4, 0, 0) RETURNING id
                """,
                run_id, json.dumps({"tool": q.tool, **q.args}), q.row_count, q.ms,
            )  # fmt: skip
        saved: dict[str, Any] = {"run_id": run_id, "case_id": None, "note_id": None, "runs": ids}
        if r.report is None:
            return saved
        cited = sorted({ids[c] for f in r.report["findings"] for c in f["cites"]})
        body = {
            **r.report,
            "unsupported_numbers": r.unsupported_numbers,
            "skipped_by_llm": r.skipped_by_llm,
            "cleared_against_rules": r.cleared_against_rules,
        }
        saved["case_id"] = await conn.fetchval(
            "INSERT INTO ledger.cases (seed_account_id, run_id) VALUES ($1, $2) RETURNING id",
            r.seed,
            run_id,
        )
        saved["note_id"] = await conn.fetchval(
            "INSERT INTO ledger.case_notes (case_id, body, cited_run_ids) VALUES ($1, $2, $3)"
            " RETURNING id",
            saved["case_id"],
            body,
            cited,
        )
        await _audit(conn, "agent", "propose_note", saved["note_id"], {"case_id": saved["case_id"]})
        return saved


async def get_case(pool: asyncpg.Pool, case_id: int) -> dict[str, Any]:
    case = await pool.fetchrow(
        "SELECT id, seed_account_id, run_id, created_at FROM ledger.cases WHERE id = $1", case_id
    )
    if case is None:
        raise RequestError(404, "case_not_found", f"case {case_id} not found")
    notes = await pool.fetch(
        "SELECT id, body, cited_run_ids, status, decided_by, decided_at, created_at"
        " FROM ledger.case_notes WHERE case_id = $1 ORDER BY id",
        case_id,
    )
    lookups = await pool.fetch(
        "SELECT id, input, row_count, latency_ms FROM ledger.agent_runs"
        " WHERE parent_id = $1 ORDER BY id",
        case["run_id"],
    )
    return {**dict(case), "notes": [dict(n) for n in notes], "lookups": [dict(q) for q in lookups]}


async def decide(pool: asyncpg.Pool, note_id: int, *, approve: bool, by: str) -> dict[str, Any]:
    """Final once made. Repeating the same decision changes nothing."""
    status = "approved" if approve else "rejected"
    async with pool.acquire() as conn, conn.transaction():
        # The lock makes a second reviewer wait, then see the first one's decision.
        note = await conn.fetchrow(
            "SELECT status, decided_by FROM ledger.case_notes WHERE id = $1 FOR UPDATE", note_id
        )
        if note is None:
            raise RequestError(404, "note_not_found", f"note {note_id} not found")
        if note["status"] == "proposed":
            await conn.execute(
                "UPDATE ledger.case_notes SET status = $2, decided_by = $3, decided_at = now()"
                " WHERE id = $1",
                note_id,
                status,
                by,
            )
            await _audit(conn, by, f"{status}_note", note_id, {})
            return {"note_id": note_id, "status": status, "decided_by": by}
        if note["status"] != status:
            raise RequestError(409, "already_decided", f"note {note_id} is {note['status']}")
        return {"note_id": note_id, "status": status, "decided_by": note["decided_by"]}


async def _audit(conn: Conn, actor: str, action: str, note_id: int, payload: Any) -> None:
    await conn.execute(
        "INSERT INTO ledger.audit_log (actor, action, target, payload) VALUES ($1, $2, $3, $4)",
        actor,
        action,
        f"note:{note_id}",
        payload,
    )
