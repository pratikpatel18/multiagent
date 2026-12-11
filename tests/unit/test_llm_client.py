import anthropic
import httpx
import pytest
from pydantic import BaseModel
from tenacity import wait_none

from core import llm_client as lc
from core.errors import LLMFailure, LLMRefusal, LLMTruncated, SchemaValidationFailed, StopRun


class Out(BaseModel):
    answer: str


class Resp:
    def __init__(self, text="{}", stop="end_turn", t_in=1000, t_out=500):
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.stop_reason = stop
        self.usage = type("U", (), {"input_tokens": t_in, "output_tokens": t_out})()


class SDK:
    def __init__(self, *items):
        self.items, self.calls = list(items), []
        self.messages = self

    async def create(self, **kw):
        self.calls.append(kw)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def status_err(code):
    req = httpx.Request("POST", "https://x")
    return anthropic.APIStatusError("e", response=httpx.Response(code, request=req), body=None)


@pytest.fixture
def make(env, monkeypatch):
    monkeypatch.setattr(lc, "_WAIT", wait_none())
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    from config import Settings

    def _make(*items):
        rec = []
        sdk = SDK(*items)
        return lc.LLMClient(Settings(_env_file=None), sdk, rec.append), sdk, rec
    return _make


def ctx(max_cost=1.0):
    return lc.RunContext(max_cost_usd=max_cost, run_id="r1")


async def test_429_retried_then_succeeds_no_temperature(make):
    c, sdk, _rec = make(status_err(429), Resp("hi"))
    res = await c.complete(purpose="decompose", system="s", prompt="p", ctx=ctx(), effort="low")
    assert res.text == "hi" and len(sdk.calls) == 2
    assert "temperature" not in sdk.calls[0] and sdk.calls[0]["output_config"]["effort"] == "low"


async def test_hung_call_is_cut_at_the_run_deadline(make):
    import asyncio
    import time

    class Hang(SDK):
        async def create(self, **kw):
            await asyncio.sleep(30)

    c, _sdk, rec = make()
    c.sdk = Hang()
    cx = ctx()
    cx.deadline = time.monotonic() + 0.05
    t0 = time.monotonic()
    with pytest.raises(StopRun) as e:  # attempt 1 times out, the retry sees the passed deadline
        await c.complete(purpose="x", system="s", prompt="p", ctx=cx)
    assert e.value.reason == "timeout" and time.monotonic() - t0 < 5 and rec[0]["success"] is False


async def test_400_not_retried(make):
    c, sdk, rec = make(status_err(400))
    with pytest.raises(LLMFailure) as ei:  # wrapped, so the run ends as LLM_FAILURE not INTERNAL_ERROR
        await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())
    assert isinstance(ei.value.__cause__, anthropic.APIStatusError)
    assert len(sdk.calls) == 1 and rec[0]["success"] is False


async def test_invalid_json_one_repair_then_ok(make):
    c, _sdk, rec = make(Resp("not json"), Resp('{"answer": "ok"}'))
    out = await c.complete_json(purpose="synthesize", system="s", prompt="p", schema=Out, ctx=ctx())
    assert out.answer == "ok" and [r["purpose"] for r in rec] == ["synthesize", "repair"]


async def test_second_failure_typed_error(make):
    c, sdk, _ = make(Resp("bad"), Resp("still bad"))
    with pytest.raises(SchemaValidationFailed):
        await c.complete_json(purpose="synthesize", system="s", prompt="p", schema=Out, ctx=ctx())
    assert len(sdk.calls) == 2


async def test_custom_validator_triggers_repair(make):
    def rule(o):
        if o.answer == "long":
            raise ValueError("too long")
    c, _sdk, _ = make(Resp('{"answer":"long"}'), Resp('{"answer":"short"}'))
    out = await c.complete_json(purpose="x", system="s", prompt="p", schema=Out, ctx=ctx(), validate=rule)
    assert out.answer == "short"


async def test_cost_accumulates_and_budget_blocks_before_call(make):
    c, sdk, rec = make(Resp(t_in=1_000_000, t_out=100_000), Resp())
    x = ctx(max_cost=2.5)
    await c.complete(purpose="a", system="s", prompt="p", ctx=x)  # 2.00 + 1.00 = 3.00
    assert x.spent_usd == pytest.approx(3.0) and rec[0]["cost_usd"] == pytest.approx(3.0)
    with pytest.raises(StopRun) as e:
        await c.complete(purpose="b", system="s", prompt="p", ctx=x)
    assert e.value.reason == "budget" and len(sdk.calls) == 1


async def test_fast_tier_prices_and_refusal_truncation(make):
    c, sdk, _ = make(Resp(t_in=1_000_000, t_out=0), Resp(stop="refusal"), Resp(stop="max_tokens"))
    x = ctx()
    await c.complete(purpose="a", system="s", prompt="p", ctx=x, tier="fast")
    assert x.spent_usd == pytest.approx(0.10) and sdk.calls[0]["model"] == "claude-haiku-5-5"
    with pytest.raises(LLMRefusal) as e:
        await c.complete(purpose="a", system="s", prompt="p", ctx=x)
    assert isinstance(e.value, LLMFailure) and e.value.code == "LLM_FAILURE"
    with pytest.raises(LLMTruncated):
        await c.complete(purpose="a", system="s", prompt="p", ctx=x)


# ---- Gemini path -------------------------------------------------------------------------
from google.genai import errors as genai_errors


class GResp:
    def __init__(self, text='{"answer": "ok"}', finish="STOP", t_in=1000, t_out=300, thoughts=200, blocked=False):
        self.text = text
        self.candidates = [] if blocked else [type("C", (), {"finish_reason": type("F", (), {"name": finish})()})()]
        self.usage_metadata = type("U", (), {"prompt_token_count": t_in, "candidates_token_count": t_out,
                                             "thoughts_token_count": thoughts})()


class GSDK:
    def __init__(self, *items):
        self.items, self.calls = list(items), []
        self.aio = type("A", (), {"models": self})()

    async def generate_content(self, **kw):
        self.calls.append(kw)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture
def gmake(env, monkeypatch):
    monkeypatch.setattr(lc, "_WAIT", wait_none())
    from config import Settings

    def _make(*items):
        sdk = GSDK(*items)
        return lc.LLMClient(Settings(_env_file=None), sdk), sdk
    return _make


async def test_gemini_is_default_provider_with_defaults(env):
    from config import Settings
    s = Settings(_env_file=None)
    assert s.llm_provider == "gemini" and s.llm_model.startswith("gemini") and s.price_in_per_mtok > 0


async def test_gemini_json_call_cost_includes_thinking_and_sends_schema(gmake):
    c, sdk = gmake(GResp())
    cx = ctx()
    out = await c.complete_json(purpose="x", system="s", prompt="p", schema=Out, ctx=cx, effort="low")
    cfg = sdk.calls[0]["config"]
    assert out.answer == "ok" and cfg.response_mime_type == "application/json"
    assert cfg.response_json_schema["properties"]["answer"] and cfg.thinking_config.thinking_budget == 1024
    assert cx.tokens_out == 500 and cx.spent_usd == pytest.approx(1000 * 1.5 / 1e6 + 500 * 7.5 / 1e6)


async def test_gemini_repair_turns_use_model_role(gmake):
    c, sdk = gmake(GResp("not json"), GResp())
    await c.complete_json(purpose="x", system="s", prompt="p", schema=Out, ctx=ctx())
    assert [m.role for m in sdk.calls[1]["contents"]] == ["user", "model", "user"]


async def test_gemini_429_retried_and_safety_max_tokens_typed(gmake):
    c, sdk = gmake(genai_errors.APIError(429, {"error": {"message": "slow"}}), GResp("hi"))
    assert (await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())).text == "hi" and len(sdk.calls) == 2
    for resp, exc in [(GResp(finish="SAFETY"), LLMRefusal), (GResp(blocked=True), LLMRefusal),
                      (GResp(finish="MAX_TOKENS"), LLMTruncated)]:
        c, _ = gmake(resp)
        with pytest.raises(exc):
            await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())


async def test_blank_key_fails_clearly(env):
    from config import Settings
    env.setenv("GEMINI_API_KEY", "")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        lc.LLMClient(Settings(_env_file=None))


async def test_retry_waits_for_provider_hint_and_rpm_spaces_calls(gmake, monkeypatch):
    class RS:  # tenacity retry state stand-in
        outcome = type("O", (), {"exception": lambda s: RuntimeError("Please retry in 23.8s.")})()
    assert lc._wait(RS()) == pytest.approx(24.8)  # _WAIT is wait_none() in tests -> hint wins
    c, _ = gmake(GResp(), GResp())
    c.s.llm_rpm = 600  # 0.1 s per call
    t0 = lc.time.monotonic()
    await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())
    await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())
    assert lc.time.monotonic() - t0 >= 0.09


async def test_a_provider_outage_after_retries_becomes_llm_failure(make):
    c, sdk, rec = make(*[status_err(503)] * lc.ATTEMPTS)
    with pytest.raises(LLMFailure):
        await c.complete(purpose="judge_evidence", system="s", prompt="p", ctx=ctx())
    assert len(sdk.calls) == lc.ATTEMPTS == 5 and rec[-1]["success"] is False


async def test_an_overload_spike_shorter_than_the_retry_window_is_survived(make):
    c, sdk, _ = make(status_err(503), status_err(503), status_err(503), status_err(503), Resp("hi"))  # 4 failures, then ok
    assert (await c.complete(purpose="synthesize", system="s", prompt="p", ctx=ctx())).text == "hi" and len(sdk.calls) == 5
