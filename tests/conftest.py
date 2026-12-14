"""Tests run against a real Postgres (never mocks), in a separate `<db>_test` database."""

import os
from urllib.parse import urlsplit

import psycopg
import pytest

_base = os.environ.get("DATABASE_URL", "postgresql://gstpilot:gstpilot@localhost:5434/gstpilot")
_parts = urlsplit(_base)
_test_db = _parts.path.lstrip("/") + "_test"
TEST_URL = _parts._replace(path="/" + _test_db).geturl()
os.environ["DATABASE_URL"] = TEST_URL  # set before app.db is imported anywhere

from app.db import init_db, seed  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(_base, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (_test_db,)).fetchone():
            c.execute(f'CREATE DATABASE "{_test_db}"')
    with psycopg.connect(TEST_URL) as c:
        c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        c.commit()
        init_db(c)
        seed(c)


@pytest.fixture
def conn():
    with psycopg.connect(TEST_URL) as c:
        yield c
