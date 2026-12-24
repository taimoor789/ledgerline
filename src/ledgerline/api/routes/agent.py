from typing import Annotated, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from ledgerline.agent.ask import ask, describe_schema, save_run
from ledgerline.agent.ratelimit import count_question, visitor
from ledgerline.agent.runner import to_json
from ledgerline.api.deps import pool
from ledgerline.ledger.errors import RequestError

OUT_OF_USAGE = "This site is out of LLM usage for now. Please try again later."

router = APIRouter(prefix="/agent", tags=["agent"])


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@router.post("/ask")
async def ask_question(body: Question, request: Request) -> dict[str, Any]:
    agent = getattr(request.app.state, "agent", None)
    if agent is None:
        raise RequestError(503, "agent_unavailable", "no LLM is configured")
    who = visitor(request.client.host if request.client else None)
    await count_question(pool(request), who, agent.rates)
    if agent.schema is None:
        agent.schema = await describe_schema(agent.pool)
    result = await ask(
        body.question, llm=agent.llm, pool=agent.pool, limits=agent.limits, schema=agent.schema
    )
    run_id = await save_run(pool(request), agent.llm.model, result)
    rows = result.rows
    if result.out_of_usage and rows is None:
        raise RequestError(503, "llm_out_of_usage", OUT_OF_USAGE)
    return {
        "run_id": run_id,
        "outcome": result.outcome,
        "answer": result.answer,
        "sql": result.sql,
        "columns": rows.columns if rows else [],
        "rows": [[to_json(v) for v in r] for r in rows.rows] if rows else [],
        "row_count": len(rows.rows) if rows else 0,
        "truncated": rows.truncated if rows else False,
        "error": OUT_OF_USAGE if result.out_of_usage else result.error,
    }
