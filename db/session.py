"""The only place that opens DB connections."""
from functools import lru_cache
from pathlib import Path

from sqlalchemy import Engine, create_engine, text

from config import get_settings

SCHEMA_SQL = Path(__file__).with_name("schema.sql")


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


def apply_schema(engine: Engine) -> None:
    # exec_driver_sql: the DDL contains `:`-free plpgsql but also `%`; bypass bind parsing.
    with engine.begin() as conn:
        conn.exec_driver_sql(SCHEMA_SQL.read_text(encoding="utf-8").replace("%", "%%"))


def drop_all(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
