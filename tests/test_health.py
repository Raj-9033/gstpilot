from fastapi.testclient import TestClient

from app.db import DATABASE_URL
from app.main import app


def test_healthz_reaches_db():
    assert TestClient(app).get("/healthz").json() == {"status": "ok"}


def test_pgvector_available():
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        assert conn.execute("SELECT '[1,2]'::vector <-> '[1,2]'::vector").fetchone()[0] == 0
