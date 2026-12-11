"""Sentence-aware chunking sized with the embedding model's own tokenizer."""
import re
from collections.abc import Callable
from dataclasses import dataclass

_SENT = re.compile(r"[^.!?\n]+(?:[.!?]+|\n|$)\s*")


@dataclass
class Chunk:
    text: str
    char_start: int
    char_end: int
    token_count: int


def _spans(text: str, size: int, count: Callable[[str], int]) -> list[tuple[int, int, int]]:
    out = []
    for m in _SENT.finditer(text):
        s, e = m.start(), m.end()
        while text[s:e].strip() and text[e - 1].isspace():
            e -= 1
        if not text[s:e].strip():
            continue
        n = count(text[s:e])
        if n <= size:
            out.append((s, e, n))
            continue
        words = list(re.finditer(r"\S+", text[s:e]))  # oversize sentence: split on words
        i = 0
        while i < len(words):
            j = i + 1
            while j < len(words) and count(text[s + words[i].start():s + words[j].end()]) <= size:
                j += 1
            a, b = s + words[i].start(), s + words[j - 1].end()
            out.append((a, b, count(text[a:b])))
            i = j
    return out


def chunk_text(
    text: str, size: int = 220, overlap: int = 40, count_tokens: Callable[[str], int] | None = None
) -> list[Chunk]:
    if count_tokens is None:
        from core.embed_service import count_tokens as count_tokens_
        count_tokens = count_tokens_
    sp = _spans(text, size, count_tokens)
    chunks: list[Chunk] = []
    i = 0
    while i < len(sp):
        j, total = i, 0
        while j < len(sp) and (j == i or total + sp[j][2] <= size):
            total += sp[j][2]
            j += 1
        a, b = sp[i][0], sp[j - 1][1]
        chunks.append(Chunk(text[a:b], a, b, count_tokens(text[a:b])))
        if j >= len(sp):
            break
        k, ov = j, 0  # walk back to build the overlap, but always advance
        while k > i + 1 and ov + sp[k - 1][2] <= overlap:
            k -= 1
            ov += sp[k][2]
        i = k
    return chunks
