"""Invoice processing as DurableQ jobs.

Intake writes the invoice row and enqueues its job in **one transaction** (the database is
the queue, so there's no dual-write: either both exist or neither does). The job's
idempotency key is the file's SHA-256: the same PDF uploaded twice is one invoice, one job,
and is charged once.
"""

import hashlib
import logging
import secrets
from datetime import UTC, datetime

import anthropic
import psycopg
from durableq import dag as dags
from durableq import queue as q
from durableq import ratelimit
from durableq.db import make_pool
from psycopg_pool import ConnectionPool

from app import costguard, pdftext, pipeline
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
    # Uploads get an unguessable id: it is the only way to read someone's upload (they are
    # not listed publicly), and it can't collide with or be pre-empted by another file.
    invoice_id = invoice_id or f"U-{secrets.token_urlsafe(12)}"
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
        last = job["attempts"] >= job["max_attempts"]
        try:
            out = pipeline.process(conn, invoice_id, job=job, budget=Budget(conn))
            if out is None:  # a person already decided it: nothing to do
                return {"skipped": "already decided"}
            return {"decision": out.decision, "status": out.status}
        except BudgetExceeded as e:
            # Not an error: no money left today. The invoice waits (the maintenance sweep
            # resumes it when there's budget again); demo mode continues.
            _pause(conn, invoice_id, audit, str(e))
            return {"paused": str(e)}
        except ExtractionError as e:
            log.info("invoice %s: %s", invoice_id, e)
            _fail(conn, invoice_id, audit, "The document could not be read as an invoice.")
            raise q.Permanent(str(e)) from e  # a bad document won't get better: DLQ
        except pdftext.ParseTimeout as e:  # a busy instance, not a bad document: retry
            if last:
                _fail(conn, invoice_id, audit, "The document took too long to read.")
                raise q.Permanent(str(e)) from e
            raise q.Retry(str(e)) from e
        except anthropic.APIStatusError as e:
            # The account itself ran dry. The API reports it as a 400 whose message says the
            # credit balance is too low; there is no dedicated error type to match instead.
            if "credit balance" in str(e.message).lower():
                _pause(conn, invoice_id, audit, "API credit exhausted")
                return {"paused": "API credit exhausted"}
            transient = isinstance(e, anthropic.RateLimitError) or e.status_code in (
                408, 409, 500, 502, 503, 504, 529)
            if transient and not last:
                raise q.Retry(f"API {e.status_code}", after=_retry_after(e)) from e
            log.warning("invoice %s: API %s: %s", invoice_id, e.status_code, e.message)
            _fail(conn, invoice_id, audit, f"The model API returned an error ({e.status_code}).")
            raise q.Permanent(f"API {e.status_code}") from e
        except Exception:
            log.exception("invoice %s: processing error", invoice_id)
            if last:  # don't leave the invoice hanging in "processing"
                _fail(conn, invoice_id, audit, "Processing failed after several attempts.")
            raise  # DurableQ retries with backoff


def _fail(conn, invoice_id: str, audit, message: str) -> None:
    """`message` is shown publicly: keep internals (SQL, stack traces) in the server log."""
    conn.execute("UPDATE invoices SET status = 'failed', error = %s WHERE id = %s",
                 (message, invoice_id))
    audit("system", "failed", {"error": message})


def _pause(conn, invoice_id: str, audit, reason: str) -> None:
    conn.execute("UPDATE invoices SET status = 'paused', error = %s WHERE id = %s",
                 (reason, invoice_id))
    audit("system", "paused", {"reason": reason})


def _retry_after(e: anthropic.APIStatusError) -> float | None:
    try:
        return float(e.response.headers.get("retry-after"))
    except (TypeError, ValueError):
        return None  # DurableQ's backoff with jitter


# ---- Maintenance, on DurableQ's scheduler (embedded with the worker)

maintenance = dags.DAG("maintenance", schedule="*/30 * * * *")


@maintenance.task()
def sweep(ctx) -> dict:
    """Two invariants a crash can break:
    1. An invoice whose job is gone for good (dead after its lease ran out on the last
       attempt, say) is marked failed, not left in "processing" forever.
    2. Paused invoices are resumed once there's budget again (a new job; the old one
       finished)."""
    with pool().connection() as conn:
        stuck = conn.execute("""
            UPDATE invoices i SET status = 'failed',
                   error = 'Processing stopped unexpectedly; it can be uploaded again.'
            FROM jobs j WHERE j.id = i.job_id AND i.status IN ('queued', 'processing')
              AND j.status IN ('failed', 'dead') RETURNING i.id""").fetchall()
        # Reservations left by a process killed mid-call were never billed: with nothing
        # running, today's reservation can only be such leftovers.
        conn.execute("""UPDATE daily_spend SET reserved = 0
                        WHERE day = (now() AT TIME ZONE 'utc')::date AND reserved > 0
                          AND NOT EXISTS (SELECT 1 FROM jobs WHERE status = 'running'
                                          AND kind = 'process_invoice')""")
        resumed = 0
        if costguard.live_enabled() and costguard.spent_today(conn) < costguard.DAILY_CAP_USD:
            bucket = datetime.now(UTC).strftime("%Y%m%d%H%M")
            for r in conn.execute("SELECT id, sha256, source FROM invoices"
                                  " WHERE status = 'paused' ORDER BY created_at LIMIT 10"):
                with conn.transaction():
                    payload = {"invoice_id": r["id"]}
                    if r["source"] == "upload":
                        payload |= {"provider": "anthropic", "cost": EST_TOKENS_PER_INVOICE}
                    job, created = q.enqueue(conn, "process_invoice", payload,
                                             idempotency_key=f"resume:{r['sha256']}:{bucket}",
                                             max_attempts=MAX_ATTEMPTS)
                    if created:
                        conn.execute("UPDATE invoices SET status = 'queued', job_id = %s,"
                                     " error = NULL WHERE id = %s", (job["id"], r["id"]))
                        resumed += 1
    return {"failed_stuck": len(stuck), "resumed": resumed}


HANDLERS = {"process_invoice": process_invoice, "dag_task": dags.run_task}
