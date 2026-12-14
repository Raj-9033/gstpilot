"""Invoice processing as DurableQ jobs.

Intake writes the invoice row and enqueues its job in **one transaction** (the database is
the queue, so there's no dual-write: either both exist or neither does). The job's
idempotency key is the file's SHA-256: the same PDF uploaded twice is one invoice, one job,
and is charged once.
"""

import hashlib
import logging

import anthropic
import psycopg
from durableq import queue as q
from durableq import ratelimit
from durableq.db import make_pool
from psycopg_pool import ConnectionPool

from app import pipeline
from app.costguard import Budget, BudgetExceeded
from app.extraction import ExtractionError

log = logging.getLogger(__name__)

# Anthropic rate budget (DurableQ reserves tokens before a job runs; a job that doesn't fit
# waits without using an attempt). Sized below a low API tier's input-tokens-per-minute
# limit, so bursts of uploads queue up instead of hitting 429s.
ratelimit.PROVIDERS["anthropic"] = (40_000.0, 40_000.0 / 60)
EST_TOKENS_PER_INVOICE = 12_000  # extraction (~3K) + agent (~4 calls, growing history)
MAX_ATTEMPTS = 4

_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    """Autocommit connections: a paid model response and its spend row are committed the
    moment they're written, so a crash later in the job can't lose them (and re-pay)."""
    global _pool
    if _pool is None:
        _pool = make_pool(max_size=4, autocommit=True)
    return _pool


def store(conn: psycopg.Connection, pdf: bytes, *, filename: str, source: str,
          invoice_id: str | None = None) -> tuple[str, str, bool]:
    """Insert the invoice row (idempotent on content). Returns (invoice_id, sha256, created).
    Call inside a transaction together with whatever starts its processing."""
    sha = hashlib.sha256(pdf).hexdigest()
    invoice_id = invoice_id or f"U-{sha[:8]}"
    row = conn.execute("INSERT INTO invoices (id, sha256, source, filename, pdf)"
                       " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING"
                       " RETURNING id", (invoice_id, sha, source, filename, pdf)).fetchone()
    if row is None:
        existing = conn.execute("SELECT id FROM invoices WHERE sha256 = %s", (sha,)).fetchone()
        return existing["id"], sha, False
    pipeline.Audit(conn, invoice_id, None)("system", "uploaded",
                                           {"filename": filename, "sha256": sha})
    return invoice_id, sha, True


def submit(conn: psycopg.Connection, pdf: bytes, *, filename: str, source: str,
           invoice_id: str | None = None, rate_budget: bool = True) -> tuple[str, bool]:
    """Store a PDF and enqueue its processing, atomically. Returns (invoice_id, created).

    rate_budget=False for the bundled samples: their responses come from the cache, so
    they shouldn't wait for API rate tokens. (The dollar guard still applies to any call.)"""
    with conn.transaction():
        invoice_id, sha, created = store(conn, pdf, filename=filename, source=source,
                                         invoice_id=invoice_id)
        if not created:
            return invoice_id, False
        payload = {"invoice_id": invoice_id}
        if rate_budget:
            payload |= {"provider": "anthropic", "cost": EST_TOKENS_PER_INVOICE}
        job, _ = q.enqueue(conn, "process_invoice", payload,
                           idempotency_key=f"invoice:{sha}", max_attempts=MAX_ATTEMPTS)
        conn.execute("UPDATE invoices SET job_id = %s WHERE id = %s", (job["id"], invoice_id))
    return invoice_id, True


def process_invoice(job: dict, _pool) -> dict:
    invoice_id = job["payload"]["invoice_id"]
    with pool().connection() as conn:
        audit = pipeline.Audit(conn, invoice_id, job)
        try:
            out = pipeline.process(conn, invoice_id, job=job, budget=Budget(conn))
            return {"decision": out.decision, "status": out.status}
        except BudgetExceeded as e:
            # Not an error: no money left today. The invoice waits; demo mode continues.
            conn.execute("UPDATE invoices SET status = 'paused', error = %s WHERE id = %s",
                         (str(e), invoice_id))
            audit("system", "paused", {"reason": str(e)})
            return {"paused": str(e)}
        except ExtractionError as e:
            _fail(conn, invoice_id, audit, f"extraction: {e}")
            raise q.Permanent(str(e)) from e  # a bad document won't get better: DLQ
        except anthropic.RateLimitError as e:
            raise q.Retry("rate limited", after=_retry_after(e)) from e
        except anthropic.APIStatusError as e:
            if "credit balance" in str(e.message).lower():  # the account itself ran dry
                conn.execute("UPDATE invoices SET status = 'paused', error = %s WHERE id = %s",
                             ("API credit exhausted", invoice_id))
                audit("system", "paused", {"reason": "API credit exhausted"})
                return {"paused": "API credit exhausted"}
            if e.status_code in (408, 409, 500, 502, 503, 504, 529):
                raise q.Retry(f"API {e.status_code}", after=_retry_after(e)) from e
            _fail(conn, invoice_id, audit, f"API {e.status_code}: {e.message}")
            raise q.Permanent(f"API {e.status_code}") from e  # bad request, auth: retry won't help
        except Exception as e:
            if job["attempts"] >= job["max_attempts"]:  # last attempt: don't leave it hanging
                _fail(conn, invoice_id, audit, f"{type(e).__name__}: {e}")
            raise  # DurableQ retries with backoff


def _fail(conn, invoice_id: str, audit, error: str) -> None:
    conn.execute("UPDATE invoices SET status = 'failed', error = %s WHERE id = %s",
                 (error[:500], invoice_id))
    audit("system", "failed", {"error": error[:500]})


def _retry_after(e: anthropic.APIStatusError) -> float | None:
    try:
        return float(e.response.headers.get("retry-after"))
    except (TypeError, ValueError):
        return None  # DurableQ's backoff with jitter


HANDLERS = {"process_invoice": process_invoice}
