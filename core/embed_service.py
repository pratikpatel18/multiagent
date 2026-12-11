"""Singleton embedding model (normalised vectors, so dot product = cosine)."""
from functools import lru_cache

import numpy as np

from config import get_settings


@lru_cache
def _model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(get_settings().embedding_model)


def embed(texts: list[str]) -> np.ndarray:
    return _model().encode(texts, normalize_embeddings=True, convert_to_numpy=True).astype("float32")


def count_tokens(text: str) -> int:
    return len(_model().tokenizer.encode(text, add_special_tokens=False))


def cosine(a: str, b: str) -> float:
    va, vb = embed([a, b])
    return float(np.clip(va @ vb, 0, 1))
