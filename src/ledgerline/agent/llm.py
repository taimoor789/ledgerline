"""One interface for every LLM provider, with recording and replay."""

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from opentelemetry.trace import SpanKind, Status, StatusCode

from ledgerline import telemetry


@dataclass(frozen=True)
class Request:
    system: str
    user: str
    max_tokens: int = 4_000


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    cost_micro_usd: int | None = None


class LLMError(Exception):
    """The provider failed or gave no usable answer. A cost of None means unknown."""

    def __init__(self, message: str, cost_micro_usd: int | None = None) -> None:
        super().__init__(message)
        self.cost_micro_usd = cost_micro_usd


class OutOfUsage(LLMError):
    """No money left: our budget, the account's credits or its spend limit."""


class LLM(Protocol):
    model: str

    async def complete(self, request: Request) -> Completion: ...


def request_key(model: str, request: Request) -> str:
    canonical = json.dumps({"model": model, **asdict(request)}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


class RecordingLLM:
    """Calls a real provider and saves each answer for replay."""

    def __init__(self, inner: LLM, path: Path) -> None:
        self.model = inner.model
        self._inner = inner
        self._path = path

    async def complete(self, request: Request) -> Completion:
        completion = await self._inner.complete(request)
        line = {"key": request_key(self.model, request), **asdict(completion)}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a") as f:
            f.write(json.dumps(line, sort_keys=True) + "\n")
        return completion


class ReplayLLM:
    """Answers from a recording. Any change to the prompt or model is a miss, not a guess."""

    def __init__(self, model: str, path: Path) -> None:
        self.model = model
        self._saved: dict[str, Completion] = {}
        for line in path.read_text().splitlines():
            row = json.loads(line)
            key = row.pop("key")
            self._saved[key] = Completion(**row)

    async def complete(self, request: Request) -> Completion:
        try:
            return self._saved[request_key(self.model, request)]
        except KeyError:
            raise LLMError("no recording for this request; record again") from None


class TracedLLM:
    """A span and metrics per call. Prompts and replies stay out: they hold customer text."""

    def __init__(self, inner: LLM) -> None:
        self.model = inner.model
        self._inner = inner

    async def complete(self, request: Request) -> Completion:
        with telemetry.tracer.start_as_current_span(
            f"chat {self.model}",
            kind=SpanKind.CLIENT,
            attributes={
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": "anthropic",
                "gen_ai.request.model": self.model,
                "gen_ai.request.max_tokens": request.max_tokens,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                done = await self._inner.complete(request)
            except LLMError as e:
                kind = "out_of_usage" if isinstance(e, OutOfUsage) else "failed"
                span.set_status(Status(StatusCode.ERROR, str(e)))
                telemetry.LLM_CALLS.labels(kind).inc()
                telemetry.LLM_COST.inc(e.cost_micro_usd or 0)
                raise
            span.set_attribute("gen_ai.usage.input_tokens", done.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", done.output_tokens)
            span.set_attribute("ledgerline.cost_micro_usd", done.cost_micro_usd or 0)
            telemetry.LLM_CALLS.labels("ok").inc()
            telemetry.LLM_COST.inc(done.cost_micro_usd or 0)
            return done
