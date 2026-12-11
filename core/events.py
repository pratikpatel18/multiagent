"""In-process event bus: per-run history (replayed by SSE in Phase 11)."""
import time
from collections import defaultdict
from typing import Any


class EventBus:
    def __init__(self) -> None:
        self._hist: dict[str, list[dict[str, Any]]] = defaultdict(list)

    def publish(self, run_id: str, type_: str, data: dict[str, Any]) -> dict[str, Any]:
        h = self._hist[run_id]
        ev = {"id": len(h) + 1, "type": type_, "data": data, "ts": time.time()}
        h.append(ev)
        return ev

    def history(self, run_id: str, after_id: int = 0) -> list[dict[str, Any]]:
        return [e for e in self._hist[run_id] if e["id"] > after_id]
