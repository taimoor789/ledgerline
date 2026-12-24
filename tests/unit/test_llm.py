from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ledgerline.agent.llm import Completion, LLMError, RecordingLLM, ReplayLLM, Request
from ledgerline.agent.runner import to_json


class Echo:
    model = "echo"

    async def complete(self, request: Request) -> Completion:
        return Completion(request.user.upper(), 3, 4, 5)


async def test_replay_returns_what_was_recorded(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "rec.jsonl"
    recorder = RecordingLLM(Echo(), path)
    first = await recorder.complete(Request("s", "hi"))
    await recorder.complete(Request("s", "bye"))
    replay = ReplayLLM("echo", path)
    assert await replay.complete(Request("s", "hi")) == first == Completion("HI", 3, 4, 5)


@pytest.mark.parametrize(
    ("model", "request_"),
    [
        ("echo", Request("changed prompt", "hi")),
        ("echo", Request("s", "other")),
        ("echo", Request("s", "hi", max_tokens=1)),
        ("other-model", Request("s", "hi")),
    ],
)
async def test_any_change_is_a_miss(tmp_path: Path, model: str, request_: Request) -> None:
    path = tmp_path / "rec.jsonl"
    await RecordingLLM(Echo(), path).complete(Request("s", "hi"))
    with pytest.raises(LLMError, match="no recording"):
        await ReplayLLM(model, path).complete(request_)


def test_to_json_never_returns_floats() -> None:
    values = (1, Decimal("2.00"), Decimal("2.5"), 0.1, None, True, datetime(2022, 9, 1, tzinfo=UTC))
    assert to_json(list(values)) == [1, 2, "2.5", "0.1", None, True, "2022-09-01T00:00:00+00:00"]
