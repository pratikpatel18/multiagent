"""The only module that talks to the Anthropic SDK. No `temperature`: depth is set by `effort`."""
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from config import Settings, get_settings
from core.errors import LLMRefusal, LLMTruncated, SchemaValidationFailed, StopRun

T = TypeVar("T", bound=BaseModel)
Effort = Literal["low", "medium", "high"]
Tier = Literal["main", "fast"]
Recorder = Callable[[dict[str, Any]], None]
_WAIT = wait_exponential_jitter(initial=1, max=8)  # tests replace with wait_none()


@dataclass
class RunContext:
    max_cost_usd: float
    run_id: str | None = None
    spent_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    deadline: float | None = None  # time.monotonic() value
    cancel_check: Callable[[], bool] | None = None  # reads cancel_requested from the DB

    def check(self) -> None:
        """Called at node entry and before every LLM call."""
        if self.cancel_check and self.cancel_check():
            raise StopRun("cancelled")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise StopRun("timeout")
        if self.spent_usd >= self.max_cost_usd:
            raise StopRun("budget")


@dataclass
class LLMResult:
    text: str
    tokens_in: int
    tokens_out: int
    cost_usd: float


def _transient(e: BaseException) -> bool:
    if isinstance(e, anthropic.APIStatusError):
        return e.status_code == 429 or e.status_code >= 500
    return isinstance(e, anthropic.APIConnectionError)  # includes timeouts


class LLMClient:
    def __init__(self, settings: Settings | None = None, sdk: Any = None,
                 recorder: Recorder | None = None):
        self.s = settings or get_settings()
        self.sdk: Any = sdk or anthropic.AsyncAnthropic(
            api_key=self.s.anthropic_api_key.get_secret_value(), max_retries=0)
        self.recorder = recorder

    def _model_and_prices(self, tier: Tier) -> tuple[str, float, float]:
        s = self.s
        if tier == "fast":
            return s.llm_model_fast, s.price_fast_in_per_mtok, s.price_fast_out_per_mtok
        return s.llm_model, s.price_in_per_mtok, s.price_out_per_mtok

    async def complete(self, *, purpose: str, system: str, prompt: str | list[dict],
                       ctx: RunContext, tier: Tier = "main", effort: Effort = "medium",
                       max_tokens: int = 16000, schema: type[BaseModel] | None = None) -> LLMResult:
        ctx.check()  # cancel / timeout / budget, all BEFORE the call
        model, p_in, p_out = self._model_and_prices(tier)
        messages: Any = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        out_cfg: Any = {"effort": effort}
        if schema is not None:
            out_cfg["format"] = {"type": "json_schema",
                                 "schema": anthropic.transform_schema(schema)}
        t0 = time.monotonic()
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3), wait=_WAIT, retry=retry_if_exception(_transient),
                reraise=True,
            ):
                with attempt:
                    resp = await self.sdk.messages.create(
                        model=model, max_tokens=max_tokens, system=system, messages=messages,
                        output_config=out_cfg)
            if resp.stop_reason == "refusal":
                raise LLMRefusal(f"{purpose}: model refused")
            if resp.stop_reason == "max_tokens":
                raise LLMTruncated(f"{purpose}: hit max_tokens={max_tokens}")
        except Exception as e:
            self._record(ctx, purpose, model, effort, 0, 0, 0.0, t0, False, repr(e)[:300])
            raise
        t_in, t_out = resp.usage.input_tokens, resp.usage.output_tokens
        cost = t_in * p_in / 1e6 + t_out * p_out / 1e6
        ctx.spent_usd += cost
        ctx.tokens_in += t_in
        ctx.tokens_out += t_out
        self._record(ctx, purpose, model, effort, t_in, t_out, cost, t0, True, None)
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return LLMResult(text, t_in, t_out, cost)

    async def complete_json(self, *, purpose: str, system: str, prompt: str, schema: type[T],
                            ctx: RunContext, tier: Tier = "main", effort: Effort = "medium",
                            max_tokens: int = 16000,
                            validate: Callable[[T], None] | None = None) -> T:
        kw: dict[str, Any] = {"system": system, "ctx": ctx, "tier": tier, "effort": effort,
                                  "max_tokens": max_tokens, "schema": schema}
        res = await self.complete(purpose=purpose, prompt=prompt, **kw)
        try:
            return self._parse(res.text, schema, validate)
        except (ValidationError, ValueError) as err:
            repair = [{"role": "user", "content": prompt},
                      {"role": "assistant", "content": res.text},
                      {"role": "user", "content": f"Your JSON was invalid: {err}\n"
                                                  "Return a corrected JSON object only."}]
            res2 = await self.complete(purpose="repair", prompt=repair, **kw)
            try:
                return self._parse(res2.text, schema, validate)
            except (ValidationError, ValueError) as err2:
                raise SchemaValidationFailed(f"{purpose}: {err2}") from err2

    @staticmethod
    def _parse(text: str, schema: type[T], validate: Callable[[T], None] | None) -> T:
        obj = schema.model_validate_json(text)
        if validate:
            validate(obj)  # raises ValueError for rules the API cannot enforce
        return obj

    def _record(self, ctx: RunContext, purpose: str, model: str, effort: str, t_in: int,
                t_out: int, cost: float, t0: float, ok: bool, error: str | None) -> None:
        if self.recorder:
            self.recorder({"run_id": ctx.run_id, "purpose": purpose, "model": model,
                           "effort": effort, "prompt_tokens": t_in, "completion_tokens": t_out,
                           "latency_ms": int((time.monotonic() - t0) * 1000), "cost_usd": cost,
                           "success": ok, "error": error})
