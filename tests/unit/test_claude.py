from typing import Any

import anthropic
import httpx2
import pytest

from ledgerline.agent import claude
from ledgerline.agent.budget import BudgetedLLM, BudgetExceeded, RunBudget
from ledgerline.agent.claude import ClaudeLLM, cost_micro_usd
from ledgerline.agent.llm import Completion, LLMError, OutOfUsage, Request
from ledgerline.agent.ratelimit import visitor

ASK = Request("system", "question", max_tokens=100)


def reply(stop: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": claude.MODEL,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "x"},
            {"type": "text", "text": "hello"},
        ],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1001, "output_tokens": 10},
    }


type Answer = int | dict[str, Any] | tuple[int, dict[str, Any]] | Exception


class Server:
    """Stands in for the API below the SDK, so the real SDK code runs."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, _: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, tuple):
            return httpx2.Response(answer[0], json=answer[1])
        if isinstance(answer, int):
            return httpx2.Response(answer, json={"error": {"type": "x", "message": "secret"}})
        return httpx2.Response(200, json=answer)

    def llm(self) -> ClaudeLLM:
        http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(self))
        return ClaudeLLM(
            "", anthropic.AsyncAnthropic(api_key="test", max_retries=0, http_client=http)
        )


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude, "RETRY_DELAYS", (0, 0))


def test_cost_rounds_up() -> None:
    assert cost_micro_usd(1_000_000, 1_000_000) == 600_000
    assert cost_micro_usd(1, 0) == 1


async def test_reads_text_and_cost() -> None:
    got = await Server(reply()).llm().complete(ASK)
    assert got == Completion("hello", 1001, 10, 106)


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
async def test_early_stop_is_an_error_with_its_cost(stop: str) -> None:
    with pytest.raises(LLMError, match=stop) as e:
        await Server(reply(stop)).llm().complete(ASK)
    assert e.value.cost_micro_usd == 106


async def test_retries_busy_then_succeeds() -> None:
    server = Server(429, 529, reply())
    assert (await server.llm().complete(ASK)).text == "hello"
    assert server.calls == 3


@pytest.mark.parametrize(("answers", "calls"), [((500, 500, 500), 3), ((400,), 1), ((401,), 1)])
async def test_refused_calls_are_free_and_hide_details(answers: tuple[int], calls: int) -> None:
    server = Server(*answers)
    with pytest.raises(LLMError) as e:
        await server.llm().complete(ASK)
    assert (e.value.cost_micro_usd, server.calls) == (0, calls)
    assert "secret" not in str(e.value)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, {"type": "invalid_request_error", "message": "Your credit balance is too low"}),
        (
            400,
            {
                "type": "invalid_request_error",
                "message": "You have reached your specified workspace API usage limits",
            },
        ),
        (402, {"type": "billing_error", "message": "x"}),
        (
            429,
            {
                "type": "rate_limit_error",
                "message": "x",
                "details": {"error_code": "enforced_spend_limit_reached"},
            },
        ),
    ],
)
async def test_no_money_left_is_its_own_error(status: int, error: dict[str, Any]) -> None:
    server = Server((status, {"type": "error", "error": error}))
    with pytest.raises(OutOfUsage):
        await server.llm().complete(ASK)
    assert server.calls == 1


async def test_timeout_is_not_retried_and_cost_is_unknown() -> None:
    server = Server(httpx2.ReadTimeout("slow"))
    with pytest.raises(LLMError) as e:
        await server.llm().complete(ASK)
    assert (e.value.cost_micro_usd, server.calls) == (None, 1)


async def test_huge_prompt_is_never_sent() -> None:
    server = Server()
    with pytest.raises(LLMError, match="too long"):
        await server.llm().complete(Request("s", "x" * claude.MAX_PROMPT_BYTES))
    assert server.calls == 0


async def test_budget_keeps_real_cost_or_the_most_if_unknown() -> None:
    server = Server(reply(), 400, httpx2.ReadTimeout("slow"))
    inner = server.llm()
    budget = RunBudget(1_000_000)
    llm = BudgetedLLM(inner, budget, inner.max_cost)
    await llm.complete(ASK)
    assert budget.spent == 106
    with pytest.raises(LLMError):
        await llm.complete(ASK)
    assert budget.spent == 106
    with pytest.raises(LLMError):
        await llm.complete(ASK)
    assert budget.spent == 106 + inner.max_cost(ASK)


async def test_spent_budget_stops_the_call() -> None:
    server = Server(reply())
    inner = server.llm()
    llm = BudgetedLLM(inner, RunBudget(inner.max_cost(ASK) - 1), inner.max_cost)
    with pytest.raises(BudgetExceeded):
        await llm.complete(ASK)
    assert server.calls == 0


def test_visitor_groups_ipv6_blocks() -> None:
    assert visitor("2001:db8::1") == visitor("2001:db8::ffff") != visitor("2001:db8:0:1::1")
    assert visitor("::ffff:10.0.0.1") == visitor("10.0.0.1") == "10.0.0.1"
    assert visitor(None) == visitor("testclient") == "unknown"
