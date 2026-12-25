from pathlib import Path

from ledgerline.agent.budget import BudgetedLLM, RunBudget
from ledgerline.agent.claude import ClaudeLLM
from ledgerline.agent.llm import LLM, RecordingLLM, ReplayLLM
from ledgerline.config import Settings


def choose(
    mode: str, model: str | None, recording: Path | None, budget_cents: int, stamp: str
) -> LLM:
    """`live` costs money, up to the budget, and is always recorded. `replay` is free."""
    if mode == "live":
        key = Settings().anthropic_api_key
        if not key:
            raise ValueError("set LEDGERLINE_ANTHROPIC_API_KEY in .env")
        claude = ClaudeLLM(key.get_secret_value())
        saved = recording or Path(f"results/evals/recording-{stamp}.jsonl")
        budget = RunBudget(budget_cents * 10_000)
        return BudgetedLLM(RecordingLLM(claude, saved), budget, claude.max_cost)
    if not model or not recording:
        raise ValueError("--mode replay needs --model and --recording")
    return ReplayLLM(model, recording)
