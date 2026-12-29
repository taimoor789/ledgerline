from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from ledgerline.agent import cases, reconcile, saved
from ledgerline.agent.ask import ask, describe_schema, save_run
from ledgerline.agent.investigate import MAX_RANKED, investigate
from ledgerline.agent.lookups import Scope, TooSlow
from ledgerline.agent.ratelimit import count_question, visitor
from ledgerline.agent.runner import to_json
from ledgerline.api.access import client_ip
from ledgerline.api.deps import pool
from ledgerline.api.schemas import Id
from ledgerline.bank import names
from ledgerline.ledger.errors import AccountNotFound, RequestError

OUT_OF_USAGE = "This site is out of LLM usage for now. Please try again later."

router = APIRouter(prefix="/agent", tags=["agent"])


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class Investigate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: Annotated[Id, Field(lt=2**63)]
    # The latest `days` before `until`, which defaults to now.
    until: AwareDatetime | None = None
    days: Annotated[int, Field(strict=True, ge=1, le=31)] = 14


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve: StrictBool
    reviewer: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, strict=True)
    ]


def _agent(request: Request) -> Any:
    agent = getattr(request.app.state, "agent", None)
    if agent is None:
        raise RequestError(503, "agent_unavailable", "no LLM is configured")
    return agent


@router.post("/ask")
async def ask_question(body: Question, request: Request) -> dict[str, Any]:
    agent = _agent(request)
    reuse, key = request.app.state.reuse_answers, saved.same_question(body.question)
    if reuse and (before := await saved.find(pool(request), "ask", key)):
        return before
    who = visitor(client_ip(request.scope, request.app.state.trusted_proxies))
    await count_question(pool(request), who, agent.rates)
    if agent.schema is None:
        agent.schema = await describe_schema(agent.pool)
    question = await names.to_numbers(pool(request), body.question)
    result = await ask(
        question, llm=agent.llm, pool=agent.pool, limits=agent.limits, schema=agent.schema
    )
    run_id = await save_run(pool(request), agent.llm.model, result)
    rows = result.rows
    if result.out_of_usage and rows is None:
        raise RequestError(503, "llm_out_of_usage", OUT_OF_USAGE)
    reply = {
        "run_id": run_id,
        "outcome": result.outcome,
        "answer": result.answer,
        "sql": result.sql,
        "columns": rows.columns if rows else [],
        "rows": [[_exact(to_json(v)) for v in r] for r in rows.rows] if rows else [],
        "row_count": len(rows.rows) if rows else 0,
        "truncated": rows.truncated if rows else False,
        "error": OUT_OF_USAGE if result.out_of_usage else result.error,
    }
    reply = await names.in_reply(pool(request), reply)
    if reuse and result.outcome != "failed" and not result.llm_failed:
        await saved.keep(pool(request), "ask", key, reply)
    return reply


def _exact(value: Any) -> Any:
    """Browsers round integers past 2^53, so send those as text."""
    return str(value) if isinstance(value, int) and abs(value) >= 2**53 else value


@router.post("/investigate")
async def investigate_account(body: Investigate, request: Request) -> dict[str, Any]:
    agent = _agent(request)
    who = visitor(client_ip(request.scope, request.app.state.trusted_proxies))
    until = body.until or datetime.now(UTC)
    reuse = request.app.state.reuse_answers
    key = f"{body.account_id} {until.astimezone(UTC).isoformat()} {body.days}"
    if reuse and (before := await saved.find(pool(request), "investigate", key)):
        return before
    await count_question(pool(request), who, agent.investigate_rates, kind="investigate:")
    scope = Scope(start=until - timedelta(days=body.days), until=until)
    try:
        r = await investigate(body.account_id, llm=agent.llm, pool=agent.pool, scope=scope)
    except TooSlow as e:
        raise RequestError(503, "too_slow", "this account took too long to trace") from e
    if r is None:
        raise AccountNotFound(f"account {body.account_id} not found")
    case = await cases.save(pool(request), agent.llm.model, r)
    known = {f.account_id: f for f in r.candidates}
    if r.seed_facts:
        known[r.seed] = r.seed_facts
    ends = {e[side] for e in r.edges for side in ("from_account_id", "to_account_id")}
    holders = await names.of_accounts(pool(request), known.keys() | ends)
    reply = {
        **case,
        "outcome": r.outcome,
        "suspicious": r.suspicious,
        "ranking": r.ranking[:MAX_RANKED],
        "report": r.report,
        "unsupported_numbers": r.unsupported_numbers,
        "holders": {str(a): name for a, name in sorted(holders.items())},
        "graph": {
            "nodes": [
                {
                    "account_id": a,
                    "name": f.name,
                    "currency": f.currency,
                }
                for a, f in sorted(known.items())
            ],
            "edges": [{k: to_json(v) for k, v in e.items()} for e in r.edges],
        },
        "error": OUT_OF_USAGE if r.out_of_usage else r.error,
    }
    if reuse and r.report is not None:
        await saved.keep(pool(request), "investigate", key, reply)
    return reply


@router.get("/cases/{case_id}")
async def read_case(case_id: int, request: Request) -> dict[str, Any]:
    return await cases.get_case(pool(request), case_id)


@router.post("/notes/{note_id}/decision")
async def decide_note(note_id: int, body: Decision, request: Request) -> dict[str, Any]:
    return await cases.decide(pool(request), note_id, approve=body.approve, by=body.reviewer)


@router.post("/reconciliations/{statement_id}/suggest")
async def suggest_matches(statement_id: int, request: Request) -> dict[str, Any]:
    agent = _agent(request)
    who = visitor(client_ip(request.scope, request.app.state.trusted_proxies))
    await count_question(pool(request), who, agent.investigate_rates, kind="reconcile:")
    async with pool(request).acquire() as conn:
        left = await reconcile.leftovers(conn, statement_id)
    if left is None:
        raise RequestError(404, "statement_not_found", f"statement {statement_id} not found")
    s = await reconcile.suggest(left, agent.llm)
    note = await reconcile.save(pool(request), agent.llm.model, statement_id, left, s)
    if s.out_of_usage:
        raise RequestError(503, "llm_out_of_usage", OUT_OF_USAGE)
    return {**note, "outcome": s.outcome, "pairs": s.pairs, "summary": s.summary, "error": s.error}
