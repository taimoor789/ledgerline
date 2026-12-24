"""Claude adapter."""

import asyncio
from typing import Final

import anthropic

from ledgerline.agent.llm import Completion, LLMError, OutOfUsage, Request

MODEL = "claude-haiku-5-5"
EFFORT: Final = "medium"
# Nano-dollars per token, for prompts up to 100K tokens. Longer ones cost 5x, so they're refused.
INPUT_NANO_USD = 100
OUTPUT_NANO_USD = 500
MAX_PROMPT_BYTES = 60_000
OVERHEAD_TOKENS = 500
RETRY_DELAYS = (1, 3)


def cost_micro_usd(input_tokens: int, output_tokens: int) -> int:
    """Rounded up, so the budget never undercounts."""
    return -(-(input_tokens * INPUT_NANO_USD + output_tokens * OUTPUT_NANO_USD) // 1000)


def _out_of_usage(e: anthropic.APIStatusError) -> bool:
    if e.status_code == 402 or isinstance(e, anthropic.EnforcedSpendLimitReachedError):
        return True
    # These two have no code of their own. If the wording changes, it's a plain LLM error.
    text = str(e.body).lower()
    return e.status_code == 400 and ("credit balance" in text or "usage limits" in text)


def _prompt_bytes(request: Request) -> int:
    return len(request.system.encode()) + len(request.user.encode())


class ClaudeLLM:
    model = MODEL

    def __init__(self, api_key: str, client: anthropic.AsyncAnthropic | None = None) -> None:
        # The SDK also retries timeouts, which may already be billed. We only retry clear refusals.
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=0, timeout=60.0
        )

    def max_cost(self, request: Request) -> int:
        """Most this request can cost: a token is at least one byte."""
        return cost_micro_usd(_prompt_bytes(request) + OVERHEAD_TOKENS, request.max_tokens)

    async def complete(self, request: Request) -> Completion:
        if _prompt_bytes(request) > MAX_PROMPT_BYTES:
            raise LLMError("prompt is too long", cost_micro_usd=0)
        message = await self._send(request)
        used = message.usage
        cost = cost_micro_usd(used.input_tokens, used.output_tokens)
        if message.stop_reason != "end_turn":
            raise LLMError(f"LLM stopped early: {message.stop_reason}", cost_micro_usd=cost)
        text = "".join(b.text for b in message.content if b.type == "text")
        return Completion(text, used.input_tokens, used.output_tokens, cost)

    async def _send(self, request: Request) -> anthropic.types.Message:
        for delay in (*RETRY_DELAYS, None):
            try:
                return await self._client.messages.create(
                    model=MODEL,
                    max_tokens=request.max_tokens,
                    system=request.system,
                    messages=[{"role": "user", "content": request.user}],
                    output_config={"effort": EFFORT},
                )
            except anthropic.APIStatusError as e:
                if _out_of_usage(e):
                    raise OutOfUsage("the LLM account is out of credit", cost_micro_usd=0) from e
                busy = e.status_code == 429 or e.status_code >= 500
                if delay is None or not busy:
                    raise LLMError(f"LLM error {e.status_code}", cost_micro_usd=0) from e
                await asyncio.sleep(delay)
            except anthropic.APIError as e:
                # No reply arrived, so it may still have been billed.
                raise LLMError("LLM did not respond") from e
        raise AssertionError("unreachable")
