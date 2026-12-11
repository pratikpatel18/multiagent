from typing import Literal

from pydantic import BaseModel


class RetrievedChunk(BaseModel):
    """One citable chunk. Lives in ResearchState['chunks'] as a plain dict (model_dump)."""
    chunk_ref: str  # S3-C2
    source_ref: str  # S3
    chunk_id: str  # source_chunks.id
    source_id: str  # sources.id
    text: str
    origin: Literal["web", "internal"]
    url: str | None = None
    title: str
    domain: str
    publisher_group: str
    published_at: str | None = None
    reliability: float
    retrieval_score: float
    sub_query_index: int
    duplicate_of: str | None = None  # chunk_ref of a near-identical earlier chunk
