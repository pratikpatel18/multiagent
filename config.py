"""Single source of configuration. Fails fast, naming the offending variable."""
from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EMBEDDING_MAX_TOKENS = 256  # all-MiniLM-L6-v2 silently truncates beyond this


# shortcut: list prices copied by hand; check provider pricing pages and override via .env.
# Gemini prices checked 2026-12-11 on aistudio.google.com/docs/pricing. gemini-3.8-flash is
# $0.75/$3.75 until 2026-12-31, then $1.50/$7.50; we use the later (higher) price so budgets stay safe.
_PROVIDER_DEFAULTS = {
    "gemini": {"llm_model": "gemini-3.8-flash", "llm_model_fast": "gemini-3.5-flash-lite",
               "price_in_per_mtok": 1.50, "price_out_per_mtok": 7.50,
               "price_fast_in_per_mtok": 0.30, "price_fast_out_per_mtok": 2.50},
    "anthropic": {"llm_model": "claude-sonnet-5-5", "llm_model_fast": "claude-haiku-5-5",
                  "price_in_per_mtok": 2.0, "price_out_per_mtok": 10.0,
                  "price_fast_in_per_mtok": 0.10, "price_fast_out_per_mtok": 0.50},
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_provider: Literal["gemini", "anthropic"] = "gemini"
    gemini_api_key: SecretStr = SecretStr("")  # blank until pasted into .env; LLMClient fails clearly
    anthropic_api_key: SecretStr = SecretStr("")
    # Unset -> the provider's default (see _PROVIDER_DEFAULTS); prices are USD per million tokens.
    llm_model: str = ""
    llm_model_fast: str = ""
    llm_rpm: int = Field(0, ge=0)  # client-side cap on LLM calls per minute; 0 = off (free tiers need it)
    price_in_per_mtok: float | None = Field(None, gt=0)
    price_out_per_mtok: float | None = Field(None, gt=0)
    price_fast_in_per_mtok: float | None = Field(None, gt=0)
    price_fast_out_per_mtok: float | None = Field(None, gt=0)
    tavily_api_key: SecretStr
    serpapi_api_key: SecretStr = SecretStr("")

    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "research"
    postgres_user: str = "research"
    postgres_password: SecretStr
    api_key: SecretStr
    allow_query_api_key: bool = False

    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    faiss_index_path: str = "/data/faiss/internal.index"
    chunk_size_tokens: int = Field(220, gt=0)
    chunk_overlap_tokens: int = Field(40, ge=0)
    top_k_per_subquery: int = Field(8, ge=5, le=10)
    max_subqueries: int = Field(5, ge=1, le=8)

    min_independent_sources: int = Field(2, ge=1, le=4)
    critique_pass_threshold: float = Field(0.80, ge=0.5, le=0.95)
    max_revisions: int = Field(3, ge=1, le=5)
    run_timeout_seconds: int = Field(600, gt=0)
    llm_call_timeout_seconds: int = Field(120, gt=0)  # per attempt; also capped at the run's time left
    run_max_cost_usd: float = Field(1.00, gt=0)
    rate_limit_per_minute: int = Field(10, gt=0)
    max_concurrent_runs: int = Field(2, gt=0)
    max_upload_mb: int = Field(10, gt=0)
    trace_full_prompts: bool = False
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _cross_checks(self) -> "Settings":
        for k, v in _PROVIDER_DEFAULTS[self.llm_provider].items():
            if not getattr(self, k):
                setattr(self, k, v)
        if self.chunk_size_tokens >= EMBEDDING_MAX_TOKENS:
            raise ValueError(
                f"CHUNK_SIZE_TOKENS must be below {EMBEDDING_MAX_TOKENS}, got {self.chunk_size_tokens}"
            )
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be less than CHUNK_SIZE_TOKENS")
        return self

    @property
    def llm_api_key(self) -> str:
        key = self.gemini_api_key if self.llm_provider == "gemini" else self.anthropic_api_key
        return key.get_secret_value()

    @property
    def database_url(self) -> str:
        pw = quote(self.postgres_password.get_secret_value(), safe="")
        return (
            f"postgresql+psycopg://{self.postgres_user}:{pw}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
