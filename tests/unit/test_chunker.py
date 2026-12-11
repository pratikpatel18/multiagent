import itertools

from core.embed_service import count_tokens
from tools.chunker import chunk_text

TEXT = " ".join(f"Sentence number {i} talks about pricing plans and enterprise features today." for i in range(120))


def test_size_overlap_offsets_and_model_limit():
    chunks = chunk_text(TEXT, 220, 40)
    assert len(chunks) > 1
    for c in chunks:
        assert TEXT[c.char_start:c.char_end] == c.text
        assert c.token_count == count_tokens(c.text)
        assert c.token_count <= 220
        assert c.text.rstrip()[-1] in ".!?"  # sentence boundaries
    for a, b in itertools.pairwise(chunks):
        assert b.char_start < a.char_end  # overlap
        assert b.char_start > a.char_start  # progress
        assert a.char_end - b.char_start > 0


def test_oversize_sentence_is_split_under_limit():
    chunks = chunk_text("word " * 1000, 220, 40)
    assert all(c.token_count <= 220 for c in chunks) and len(chunks) >= 4


def test_empty_and_short():
    assert chunk_text("") == []
    assert [c.text for c in chunk_text("Just one sentence.")] == ["Just one sentence."]
