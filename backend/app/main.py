"""GSTPilot HTTP API."""

import os

import psycopg
from fastapi import FastAPI

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://gstpilot:gstpilot@localhost:5434/gstpilot")

app = FastAPI(title="GSTPilot")


@app.get("/healthz")
def healthz() -> dict:
    # Plain (sync) def: FastAPI runs it in a thread, so the blocking DB call doesn't stall the loop.
    with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}
