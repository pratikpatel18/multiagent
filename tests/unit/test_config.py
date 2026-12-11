import pytest
from pydantic import ValidationError

from config import Settings
from tests.conftest import REQUIRED


@pytest.mark.parametrize("var", list(REQUIRED))
def test_missing_required_names_variable(env, var):
    env.delenv(var)
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)
    assert var.lower() in str(e.value).lower()


@pytest.mark.parametrize("var", ["PRICE_IN_PER_MTOK", "PRICE_OUT_PER_MTOK",
                                  "PRICE_FAST_IN_PER_MTOK", "PRICE_FAST_OUT_PER_MTOK"])
def test_zero_price_rejected(env, var):
    env.setenv(var, "0")
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)
    assert var.lower() in str(e.value).lower()


def test_chunk_size_must_be_below_embedding_limit(env):
    env.setenv("CHUNK_SIZE_TOKENS", "256")
    with pytest.raises(ValidationError, match="CHUNK_SIZE_TOKENS"):
        Settings(_env_file=None)


def test_overlap_must_be_less_than_size(env):
    env.setenv("CHUNK_OVERLAP_TOKENS", "220")
    with pytest.raises(ValidationError, match="CHUNK_OVERLAP_TOKENS"):
        Settings(_env_file=None)


def test_valid_defaults(env):
    s = Settings(_env_file=None)
    assert s.chunk_size_tokens == 220 and "pw" in s.database_url
