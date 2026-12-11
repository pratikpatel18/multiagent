"""The only module that talks to an LLM SDK (Gemini or Anthropic). No `temperature`: depth is set by `effort`."""
import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

import anthropic
import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from config import Settings, get_settings
from core.errors import (
    AppError,
    LLMFailure,
    LLMRefusal,
    LLMTruncated,
    SchemaValidationFailed,
    StopRun,
)

T = TypeVar("T", bound=BaseModel)
Effort = Literal["low", "medium", "high"]
Tier = Literal["main", "fast"]
Recorder = Callable[[dict[str, Any]], None]
ATTEMPTS = 5  # 429/5xx/timeouts: waits of about 2+4+8+16 s, so a short provider overload spike does not fail a run
_WAIT = wait_exponential_jitter(initial=2, max=16)  # tests replace with wait_none()
_RETRY_IN = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)


def _wait(rs: Any) -> float:
    """Exponential jitter, but never shorter than the provider's own 'retry in Ns' hint (capped)."""
    base = _WAIT(rs)
    exc = rs.outcome.exception() if rs.outcome else None
    m = _RETRY_IN.search(str(exc)) if exc else None
    return max(base, min(float(m.group(1)) + 1, 60.0)) if m else base
# Gemini thinking tokens count against max_output_tokens and are billed as output.
_THINKING = {"low": 1024, "medium": 4096, "high": 8192}
_GEMINI_REFUSAL = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"}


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
    if isinstance(e, genai_errors.APIError):
        return e.code == 429 or e.code >= 500
    if isinstance(e, TimeoutError):  # our own per-call cap (asyncio.TimeoutError is TimeoutError on 3.11+)
        return True
    if isinstance(e, httpx.TransportError):  # Gemini SDK is httpx-based; includes timeouts
        return True
    if isinstance(e, anthropic.APIStatusError):
        return e.status_code == 429 or e.status_code >= 500
    return isinstance(e, anthropic.APIConnectionError)  # includes timeouts


class LLMClient:
    def __init__(self, settings: Settings | None = None, sdk: Any = None,
                 recorder: Recorder | None = None):
        self.s = settings or get_settings()
        self.gemini = self.s.llm_provider == "gemini"
        if sdk is None:
            if not self.s.llm_api_key:
                name = "GEMINI_API_KEY" if self.gemini else "ANTHROPIC_API_KEY"
                raise ValueError(f"{name} is empty; set it in .env (LLM_PROVIDER={self.s.llm_provider})")
            sdk = (genai.Client(api_key=self.s.llm_api_key) if self.gemini
                   else anthropic.AsyncAnthropic(api_key=self.s.llm_api_key, max_retries=0))
        self.sdk: Any = sdk
        self.recorder = recorder
        self._gate = asyncio.Lock()
        self._next_ok = 0.0

    def _model_and_prices(self, tier: Tier) -> tuple[str, float, float]:
        s = self.s
        if tier == "fast":
            return s.llm_model_fast, s.price_fast_in_per_mtok or 0.0, s.price_fast_out_per_mtok or 0.0
        return s.llm_model, s.price_in_per_mtok or 0.0, s.price_out_per_mtok or 0.0  # set by Settings

    async def complete(self, *, purpose: str, system: str, prompt: str | list[dict],
                       ctx: RunContext, tier: Tier = "main", effort: Effort = "medium",
                       max_tokens: int = 16000, schema: type[BaseModel] | None = None) -> LLMResult:
        ctx.check()  # cancel / timeout / budget, all BEFORE the call
        model, p_in, p_out = self._model_and_prices(tier)
        t0 = time.monotonic()
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(ATTEMPTS), wait=_wait, retry=retry_if_exception(_transient),
                reraise=True,
            ):
                with attempt:
                    ctx.check()  # a retry must not outlive cancel / deadline / budget
                    cap = self.s.llm_call_timeout_seconds
                    left = (ctx.deadline - time.monotonic()) if ctx.deadline is not None else 1e9
                    try:
                        text, stop, t_in, t_out = await asyncio.wait_for(
                            self._call(model, system, prompt, effort, max_tokens, schema),
                            timeout=max(0.001, min(cap, left)))
                    except TimeoutError:
                        if left <= cap:  # it was the run's deadline that cut the call: no retry, no time left
                            raise StopRun("timeout") from None
                        raise
            if stop == "refusal":
                raise LLMRefusal(f"{purpose}: model refused")
            if stop == "max_tokens":
                raise LLMTruncated(f"{purpose}: hit max_tokens={max_tokens}")
        except Exception as e:
            self._record(ctx, purpose, model, effort, 0, 0, 0.0, t0, False, repr(e)[:300])
            if isinstance(e, AppError | StopRun):
                raise
            raise LLMFailure(f"{purpose}: provider error {e.__class__.__name__} after retries") from e  # run code LLM_FAILURE, not INTERNAL_ERROR
        cost = t_in * p_in / 1e6 + t_out * p_out / 1e6
        ctx.spent_usd += cost
        ctx.tokens_in += t_in
        ctx.tokens_out += t_out
        self._record(ctx, purpose, model, effort, t_in, t_out, cost, t0, True, None)
        return LLMResult(text, t_in, t_out, cost)

    async def _throttle(self) -> None:
        if not self.s.llm_rpm:
            return
        async with self._gate:  # one call slot every 60/rpm seconds, shared by parallel agents
            now = time.monotonic()
            await asyncio.sleep(max(0.0, self._next_ok - now))
            self._next_ok = max(now, self._next_ok) + 60.0 / self.s.llm_rpm

    async def _call(self, model: str, system: str, prompt: str | list[dict], effort: Effort,
                    max_tokens: int, schema: type[BaseModel] | None) -> tuple[str, str, int, int]:
        """One provider call -> (text, stop in ok|refusal|max_tokens, tokens_in, tokens_out)."""
        await self._throttle()
        if self.gemini:
            turns = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
            contents = [genai_types.Content(role="model" if m["role"] == "assistant" else "user",
                                            parts=[genai_types.Part(text=m["content"])]) for m in turns]
            cfg = genai_types.GenerateContentConfig(
                system_instruction=system, max_output_tokens=max_tokens,
                thinking_config=genai_types.ThinkingConfig(thinking_budget=_THINKING[effort]),
                **({"response_mime_type": "application/json",
                    "response_json_schema": schema.model_json_schema()} if schema else {}))
            r = await self.sdk.aio.models.generate_content(model=model, contents=contents, config=cfg)
            u = r.usage_metadata
            t_in = (u.prompt_token_count or 0) if u else 0
            t_out = ((u.candidates_token_count or 0) + (u.thoughts_token_count or 0)) if u else 0
            if not r.candidates:  # the prompt itself was blocked
                return "", "refusal", t_in, t_out
            reason = getattr(r.candidates[0].finish_reason, "name", str(r.candidates[0].finish_reason))
            stop = ("refusal" if reason in _GEMINI_REFUSAL
                    else "max_tokens" if reason == "MAX_TOKENS" else "ok")
            return r.text or "", stop, t_in, t_out
        out_cfg: Any = {"effort": effort}
        if schema is not None:
            out_cfg["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        msgs: Any = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        resp = await self.sdk.messages.create(model=model, max_tokens=max_tokens, system=system,
                                              messages=msgs, output_config=out_cfg)
        stop = "refusal" if resp.stop_reason == "refusal" else (
            "max_tokens" if resp.stop_reason == "max_tokens" else "ok")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return text, stop, resp.usage.input_tokens, resp.usage.output_tokens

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
