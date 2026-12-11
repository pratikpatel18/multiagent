import pytest
from pydantic import BaseModel

from core.errors import StopRun
from core.llm_client import RunContext
from tests.fakes import FakeLLM


class M(BaseModel):
    a: int


async def test_scripted_per_purpose_and_errors():
    f = FakeLLM({"x": [{"a": 1}, RuntimeError("boom")]}, cost_per_call=0.5)
    c = RunContext(max_cost_usd=0.4)
    assert (await f.complete_json(purpose="x", schema=M, ctx=c)).a == 1
    with pytest.raises(StopRun):  # budget spent after first call
        await f.complete_json(purpose="x", schema=M, ctx=c)
    with pytest.raises(RuntimeError):
        await f.complete_json(purpose="x", schema=M, ctx=RunContext(max_cost_usd=9))
