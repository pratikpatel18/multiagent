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
        ctx.check()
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
                            validate: Any = None, **kw: Any) -> Any:
        from core.errors import SchemaValidationFailed

        def build(item: Any) -> Any:
            return item if isinstance(item, schema) else schema.model_validate(item)

        self.calls.append({"purpose": purpose, "schema": schema, **kw})
        obj = build(self._next(purpose, ctx))
        if validate is None:
            return obj
        try:
            validate(obj)
            return obj
        except ValueError as err:  # mirrors LLMClient: exactly one repair attempt
            self.calls.append({"purpose": "repair", "schema": schema, "error": str(err), **kw})
            obj = build(self._next("repair", ctx))
            try:
                validate(obj)
            except ValueError as err2:
                raise SchemaValidationFailed(f"{purpose}: {err2}") from err2
            return obj
