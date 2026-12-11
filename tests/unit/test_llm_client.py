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


async def test_400_not_retried(make):
    c, sdk, rec = make(status_err(400))
    with pytest.raises(anthropic.APIStatusError):
        await c.complete(purpose="x", system="s", prompt="p", ctx=ctx())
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
