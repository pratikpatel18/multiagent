"""Persistent internal vector index. Row number == source_chunks.faiss_id."""
import threading
from collections.abc import Callable
from pathlib import Path

import faiss
import numpy as np

DIM = 384
Embed = Callable[[list[str]], np.ndarray]


def _default_embed(texts: list[str]) -> np.ndarray:
    from core.embed_service import embed
    return embed(texts)


class FaissRetriever:
    def __init__(self, path: str | Path, embed: Embed = _default_embed, dim: int = DIM):
        self.path, self.embed, self.dim = Path(path), embed, dim
        self._lock = threading.RLock()  # faiss indexes are not safe for concurrent add / search
        self.index = faiss.read_index(str(self.path)) if self.path.exists() else self._new()

    def _new(self) -> faiss.Index:
        return faiss.IndexFlatIP(self.dim)

    @property
    def ntotal(self) -> int:
        return int(self.index.ntotal)

    def add(self, texts: list[str]) -> list[int]:
        with self._lock:
            start = self.ntotal
            self.index.add(self.embed(texts))
            return list(range(start, self.ntotal))

    def search(self, query: str, k: int = 5, min_score: float = 0.30) -> list[tuple[int, float]]:
        with self._lock:
            if self.ntotal == 0:
                return []
            scores, ids = self.index.search(self.embed([query]), min(k, self.ntotal))
        return [(int(i), float(s)) for i, s in zip(ids[0], scores[0], strict=True)
                if i >= 0 and s >= min_score]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        faiss.write_index(self.index, str(self.path))

    def rebuild(self, texts: list[str]) -> list[int]:
        """Delete = rebuild from the remaining chunk texts; returns the new ids in order. The old index
        stays in place until the new one is complete, so a failure leaves it untouched."""
        fresh = self._new()
        if texts:
            fresh.add(self.embed(texts))
        with self._lock:
            self.index = fresh
            self.save()
        return list(range(len(texts)))

    def truncate(self, n: int) -> None:
        """Drop everything after the first n vectors (undo an add whose database insert failed)."""
        with self._lock:
            if self.ntotal > n:
                self.index.remove_ids(faiss.IDSelectorRange(n, self.ntotal))

    def is_consistent(self, db_count: int) -> bool:
        return self.ntotal == db_count
