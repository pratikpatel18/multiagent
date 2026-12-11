"""FakeLLM: same interface as LLMClient, scripted per `purpose`; entries may be exceptions."""
from collections import defaultdict
from typing import Any

from pydantic import BaseModel

from core.llm_client import LLMResult, RunContext


class FakeLLM:
    def __init__(self, script: dict[str, list[Any]] | None = None, cost_per_call: float = 0.0):
        self.script = defaultdict(list, {k: list(v) for k, v in (script or {}).items()})
        self.calls: list[dict[str, Any]] = []
        self.cost = cost_per_call

    def _next(self, purpose: str, ctx: RunContext) -> Any:
        from core.errors import StopRun
        if ctx.spent_usd >= ctx.max_cost_usd:
            raise StopRun("budget")
        if not self.script[purpose]:
            raise AssertionError(f"FakeLLM: no scripted response left for purpose {purpose!r}")
        item = self.script[purpose].pop(0)
        if isinstance(item, BaseException):
            raise item
        ctx.spent_usd += self.cost
        return item

    async def complete(self, *, purpose: str, ctx: RunContext, **kw: Any) -> LLMResult:
        self.calls.append({"purpose": purpose, **kw})
        return LLMResult(str(self._next(purpose, ctx)), 0, 0, self.cost)

    async def complete_json(self, *, purpose: str, schema: type[BaseModel], ctx: RunContext,
                            **kw: Any) -> Any:
        self.calls.append({"purpose": purpose, "schema": schema, **kw})
        item = self._next(purpose, ctx)
        return item if isinstance(item, schema) else schema.model_validate(item)
