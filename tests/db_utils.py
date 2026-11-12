from __future__ import annotations

import os

from sqlalchemy import create_engine, text

from app.db.base import Base
from app.db import models  # noqa: F401

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://amazon_ae:amazon_ae@127.0.0.1:55432/amazon_ae_test",
)


def reset_schema() -> None:
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    engine.dispose()


def truncate_all() -> None:
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    if tables:
        with engine.begin() as connection:
            connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    engine.dispose()
