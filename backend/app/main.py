"""GSTPilot HTTP API. The contract is docs/API.md.

On startup: create/upgrade the schema (DurableQ's and ours), load master data and the policy
index, load cached model results for the sample invoices (so the demo makes no API calls),
enqueue the samples, and, with EMBEDDED_WORKER_CONCURRENCY=N, run DurableQ's worker inside
this process (single free instance).
"""

import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from durableq import embedded
from durableq.db import make_pool
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from psycopg import Connection
from pydantic import BaseModel, Field

from app import costguard, jobs, pdftext, pipeline, retrieval
from app.db import LLM_CACHE, ROOT, init_db, load_llm_cache, seed

MAX_BYTES = 2 * 1024 * 1024
# Behind exactly one proxy we trust (Render), the client is the right-most X-Forwarded-For
# entry: anything to its left was written by the client and can be forged.
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"
REVIEW_TOKEN = os.environ.get("REVIEW_TOKEN", "")
MAX_PAGES = 3
RESULTS = ROOT / "eval" / "results.json"
SAMPLES = ROOT / "data" / "samples"
log = logging.getLogger("gstpilot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app.state.pool = make_pool(max_size=8, autocommit=True, check=True)
    with app.state.pool.connection() as conn:
        init_db(conn)
        seed(conn)
        retrieval.index_policy(conn)
        # The samples are a demo of *cached* results. Without the cache file they would be
        # processed live at boot and spend the public daily budget, so they wait for it.
        if load_llm_cache(conn):
            n = seed_samples(conn)
            if n:
                log.info("enqueued %d sample invoices", n)
        else:
            log.warning("no %s: sample invoices not enqueued (run eval/run.py)", LLM_CACHE.name)
    stop = None
    concurrency = int(os.environ.get("EMBEDDED_WORKER_CONCURRENCY", 0))
    if concurrency > 0:
        stop = embedded.start(jobs.HANDLERS, concurrency)
    yield
    if stop:
        stop()
    app.state.pool.close()


def seed_samples(conn: Connection) -> int:
    """Enqueue the sample invoices once, in arrival order (INV-001 first)."""
    created = 0
    for pdf in sorted(SAMPLES.glob("INV-*.pdf")):
        _, new = jobs.submit(conn, pdf.read_bytes(), filename=pdf.name, source="sample",
                             invoice_id=pdf.stem, rate_budget=False)
        created += new
    return created


app = FastAPI(title="GSTPilot", version="1.0.0", lifespan=lifespan,
              description="AI agent for Indian GST invoice reconciliation. See docs/API.md.")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(",")
                   if o],
    allow_methods=["GET", "POST"], allow_headers=["Content-Type", "Authorization"],
    expose_headers=["Retry-After"])  # the UI shows when to retry after a 429


@app.middleware("http")
async def limit_body(request: Request, call_next):
    """Refuse oversized bodies before they are read: UploadFile would otherwise spool a
    multi-GB request to disk before the 2 MB check."""
    length = request.headers.get("content-length")
    if request.method == "POST" and (not length or not length.isdigit()
                                     or int(length) > MAX_BYTES + 64 * 1024):
        return JSONResponse({"detail": "Request body too large or without a length."}, 413)
    return await call_next(request)


def db(request: Request):
    with request.app.state.pool.connection() as conn:
        yield conn


DB = Annotated[Connection, Depends(db)]


def _row_or_404(row, what: str):
    if row is None:
        raise HTTPException(404, f"{what} not found")
    return row


def _money(x) -> str | None:
    return None if x is None else str(x)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if TRUST_PROXY and forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------- health and status

@app.get("/healthz")
def healthz(conn: DB) -> dict:
    conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/api/status")
def status(conn: DB) -> dict:
    spent = costguard.spent_today(conn)
    return {"demo_mode": True,
            "live_upload": costguard.live_enabled() and spent < costguard.DAILY_CAP_USD,
            "daily_cap_usd": str(costguard.DAILY_CAP_USD), "spent_today_usd": str(spent),
            "limits": {"max_mb": MAX_BYTES // (1024 * 1024), "max_pages": MAX_PAGES,
                       "per_minute": costguard.PER_IP_PER_MINUTE,
                       "per_day": costguard.PER_IP_PER_DAY}}


# ---------------------------------------------------------------- invoices

Status = Literal["queued", "processing", "approved", "in_review", "rejected", "failed", "paused"]


@app.get("/api/invoices")
def list_invoices(conn: DB, status: Status | None = None,
                  limit: Annotated[int, Query(ge=1, le=200)] = 100) -> dict:
    rows = conn.execute("""
        SELECT id, source, filename, status, decision, vendor_name, vendor_gstin, invoice_no,
               grand_total, coalesce(jsonb_array_length(findings), 0) AS finding_count,
               coalesce(model_cost_usd, cost_usd) AS cost_usd, created_at
        FROM invoices
        -- Only the samples are listed: an upload is visible only to whoever has its id.
        WHERE source = 'sample' AND (%(s)s::text IS NULL OR status = %(s)s)
        ORDER BY created_at DESC, id DESC LIMIT %(n)s""", {"s": status, "n": limit}).fetchall()
    return {"items": [{**r, "grand_total": _money(r["grand_total"]),
                       "cost_usd": _money(r["cost_usd"])} for r in rows]}


@app.get("/api/invoices/{invoice_id}")
def get_invoice(invoice_id: str, conn: DB) -> dict:
    inv = _row_or_404(conn.execute("""
        SELECT i.id, i.source, i.filename, i.status, i.decision, i.error,
               coalesce(i.model_cost_usd, i.cost_usd) AS cost_usd,
               i.latency_ms, i.created_at, i.processed_at, i.extraction, i.findings, i.agent,
               j.id AS job_id, j.status AS job_status, j.attempts AS job_attempts
        FROM invoices i LEFT JOIN jobs j ON j.id = i.job_id WHERE i.id = %s""",
                                   (invoice_id,)).fetchone(), "invoice")
    review = conn.execute("SELECT reason, recommended, status, reviewer, note, decided_at"
                          " FROM reviews WHERE invoice_id = %s", (invoice_id,)).fetchone()
    agent = inv["agent"]
    if agent:
        clauses = retrieval.get_clauses(conn, agent.get("cited_clauses", []))
        agent = {"recommendation": agent["recommendation"], "confidence": agent["confidence"],
                 "explanation": agent["explanation"], "cited_clauses": clauses,
                 "steps": agent["steps"]}
    return {
        "id": inv["id"], "source": inv["source"], "filename": inv["filename"],
        "status": inv["status"], "decision": inv["decision"], "error": inv["error"],
        "cost_usd": _money(inv["cost_usd"]), "latency_ms": inv["latency_ms"],
        "created_at": inv["created_at"], "processed_at": inv["processed_at"],
        "extraction": inv["extraction"], "findings": inv["findings"], "agent": agent,
        "review": review,
        "job": {"id": inv["job_id"], "status": inv["job_status"],
                "attempts": inv["job_attempts"]} if inv["job_id"] else None,
    }


@app.get("/api/invoices/{invoice_id}/pdf")
def get_pdf(invoice_id: str, conn: DB) -> Response:
    row = _row_or_404(conn.execute("SELECT pdf, filename FROM invoices WHERE id = %s",
                                   (invoice_id,)).fetchone(), "invoice")
    return Response(bytes(row["pdf"]), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{invoice_id}.pdf"',
                             "X-Content-Type-Options": "nosniff"})


@app.get("/api/invoices/{invoice_id}/audit")
def get_audit(invoice_id: str, conn: DB) -> list[dict]:
    _row_or_404(conn.execute("SELECT 1 FROM invoices WHERE id = %s", (invoice_id,)).fetchone(),
                "invoice")
    return conn.execute("SELECT id, at, actor, event, detail, job_id, attempt FROM audit_log"
                        " WHERE invoice_id = %s ORDER BY id", (invoice_id,)).fetchall()


@app.post("/api/invoices", status_code=202)
def upload(file: UploadFile, request: Request, conn: DB):
    # A plain def: FastAPI runs it in a thread, so parsing never blocks the event loop.
    # Cheapest checks first; parsing (a child process) only for admitted uploads.
    pdf = file.file.read(MAX_BYTES + 1)
    if len(pdf) > MAX_BYTES:
        raise HTTPException(413, f"File is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(415, "Only PDF files are accepted.")

    existing = conn.execute("SELECT id, status, source FROM invoices WHERE sha256 = %s",
                            (hashlib.sha256(pdf).hexdigest(),)).fetchone()
    if existing:  # same file again: no new work, no new charge, no rate-limit token spent
        if existing["source"] == "upload":
            # Its id is the first uploader's access key: don't hand it to someone else.
            raise HTTPException(409, "This exact file was already uploaded. Open it with the "
                                     "link you got then.")
        return {"id": existing["id"], "status": existing["status"], "duplicate": True}

    ip = client_ip(request)
    log.info("upload from %s (x-forwarded-for: %s)", ip, request.headers.get("x-forwarded-for"))
    ok, retry_after, reason = costguard.admit_upload(conn, ip)
    if not ok:
        if retry_after:
            return JSONResponse({"detail": reason}, status_code=429,
                                headers={"Retry-After": str(int(retry_after) + 1)})
        return JSONResponse({"detail": reason, "demo_mode": True}, status_code=503)
    try:
        pages = pdftext.parse(pdf)["pages"]  # sandboxed: a crafted PDF can't hurt the API
    except pdftext.UnreadablePDF as e:
        raise HTTPException(415, "The file is not a readable PDF.") from e
    except pdftext.ParseTimeout as e:
        raise HTTPException(413, "The PDF is too complex to process.") from e
    if pages > MAX_PAGES:
        raise HTTPException(413, f"Invoices are limited to {MAX_PAGES} pages.")
    name = Path(file.filename or "upload.pdf").name[:120]
    invoice_id, created = jobs.submit(conn, pdf, filename=name, source="upload")
    return {"id": invoice_id, "status": "queued", "duplicate": not created}


# ---------------------------------------------------------------- human review

@app.get("/api/reviews")
def list_reviews(conn: DB,
                 status: Literal["pending", "approved", "rejected"] = "pending") -> list[dict]:
    rows = conn.execute("""
        SELECT r.invoice_id, r.reason, r.recommended, r.status, r.created_at,
               i.vendor_name, i.invoice_no, i.grand_total
        FROM reviews r JOIN invoices i ON i.id = r.invoice_id
        WHERE r.status = %s AND i.source = 'sample'
        ORDER BY r.created_at, r.invoice_id""", (status,)).fetchall()
    return [{**r, "grand_total": _money(r["grand_total"])} for r in rows]


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=5, max_length=1000, description="Reason (policy AP-4.4)")


@app.post("/api/reviews/{invoice_id}/decision")
def decide_review(invoice_id: str, body: Decision, conn: DB,
                  authorization: Annotated[str, Header()] = "") -> dict:
    """Sample invoices can be decided by any demo visitor (synthetic data, nothing is paid).
    A real upload needs the approver token: an uploader must not approve their own invoice.
    ponytail: one shared token, no per-user identity; use an IdP (as the MCP server does)
    and take `reviewer` from the token for multi-user deployments (AP-4.5)."""
    src = conn.execute("SELECT source FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
    if src and src["source"] == "upload":
        token = authorization.removeprefix("Bearer ").strip()
        if not REVIEW_TOKEN or not hmac.compare_digest(token.encode(), REVIEW_TOKEN.encode()):
            raise HTTPException(401, "Decisions on uploaded invoices need the approver token.")
    try:
        return pipeline.decide_review(conn, invoice_id, body.decision, body.reviewer, body.note)
    except pipeline.NoPendingReview as e:
        message = "Already decided." if e.exists else "No review for this invoice."
        raise HTTPException(409 if e.exists else 404, message) from e


# ---------------------------------------------------------------- policy, evals, ops

@app.get("/api/policy")
def list_policy(conn: DB) -> list[dict]:
    rows = conn.execute("SELECT id, title, body FROM policy_clauses").fetchall()
    return sorted(rows, key=lambda r: [int(x) for x in r["id"][3:].split(".")])


@app.get("/api/policy/{clause_id}")
def get_policy(clause_id: str, conn: DB) -> dict:
    return _row_or_404(next(iter(retrieval.get_clauses(conn, [clause_id])), None), "clause")


@app.get("/api/evals")
def evals() -> dict:
    return json.loads(RESULTS.read_text()) if RESULTS.exists() else {"runs": []}


@app.get("/api/ops/failed")
def failed_jobs(conn: DB) -> list[dict]:
    # Upload ids are access keys and job errors can quote document content: show them only
    # for the samples.
    return conn.execute("""
        SELECT j.id AS job_id, j.status, j.attempts, j.finished_at,
               CASE WHEN i.source = 'sample' THEN i.id END AS invoice_id,
               CASE WHEN i.source = 'sample' THEN left(j.last_error, 200) END AS last_error
        FROM jobs j LEFT JOIN invoices i ON i.id = j.payload->>'invoice_id'
        WHERE j.kind = 'process_invoice' AND j.status IN ('failed', 'dead')
        ORDER BY j.finished_at DESC NULLS LAST LIMIT 100""").fetchall()
