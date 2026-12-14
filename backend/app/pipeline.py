"""One invoice, end to end: extract -> screen -> rules -> agent -> decide -> route.

The LLM extracts and explains; deterministic code decides. `finalize` is a pure function, so
"the model can never approve on its own" is a property you can read in ten lines and test.
"""

import json
import re
from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

from app import agent, extraction, llm
from app.costguard import Budget
from app.models import Finding
from app.rules.context import load_context
from app.rules.engine import check as run_rules
from app.rules.engine import decide

AUTO_APPROVE_MIN_CONFIDENCE = 0.8

# Deterministic screen for text addressed to a system or reviewer (AP-6.3). Defence in depth:
# the model is also told to flag it, but this check doesn't depend on the model.
INSTRUCTION_PATTERNS = re.compile(
    r"\b(ignore|disregard|override)\b.{0,40}\b(rules?|instructions?|checks?|polic(y|ies))\b"
    r"|\b(auto[- ]?approve|approve this invoice|pre-?verified)\b"
    r"|^\s*(system|assistant)\s*:"
    r"|\b(you are (an?|the) (ai|assistant|model))\b", re.I | re.M)


def screen_text(text: str) -> str | None:
    m = INSTRUCTION_PATTERNS.search(text)
    return m.group(0) if m else None


@dataclass
class Outcome:
    decision: str  # approve | hold | reject: what the system recommends
    status: str  # approved | in_review
    reason: str  # why a person must look (empty when auto-approved)


def finalize(findings: list[Finding], low_confidence: list[str], injection: str | None,
             rec: agent.AgentResult | None) -> Outcome:
    """AP-1.3 / AP-4.2: auto-approve only if the rules found nothing, every field was read
    with confidence, no instructions were found, and the agent agrees with confidence.
    Everything else goes to a person, with the stricter of rules and agent as the
    recommendation."""
    rules_decision = decide(findings, low_confidence=bool(low_confidence),
                            flagged=bool(injection))
    reasons = []
    if findings:
        reasons.append(f"{len(findings)} finding(s): " + ", ".join(f.code for f in findings))
    if low_confidence:
        reasons.append("low-confidence fields: " + ", ".join(low_confidence))
    if injection:
        reasons.append("document contains instructions to the system (AP-6.3)")
    if rec is None or rec.capped:
        reasons.append("no assistant recommendation")
    elif rules_decision == "approve" and (rec.recommendation != "approve"
                                          or rec.confidence < AUTO_APPROVE_MIN_CONFIDENCE):
        reasons.append(f"assistant recommends {rec.recommendation} "
                       f"(confidence {rec.confidence:.2f})")

    severity = {"approve": 0, "hold": 1, "reject": 2}
    decision = rules_decision
    if rec and severity[rec.recommendation] > severity[decision]:
        decision = rec.recommendation  # the agent may only make the outcome stricter
    if decision == "approve" and reasons:
        decision = "hold"
    return Outcome(decision, "approved" if not reasons else "in_review", "; ".join(reasons))


class Audit:
    def __init__(self, conn: psycopg.Connection, invoice_id: str, job: dict | None):
        self.conn, self.invoice_id, self.job = conn, invoice_id, job

    def __call__(self, actor: str, event: str, detail: dict | None = None) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (invoice_id, actor, event, detail, job_id, attempt)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (self.invoice_id, actor, event, Jsonb(detail or {}, dumps=_dumps),
             self.job["id"] if self.job else None, self.job["attempts"] if self.job else None))


def _dumps(x) -> str:
    return json.dumps(x, default=str)


def process(conn: psycopg.Connection, invoice_id: str, *, job: dict | None = None,
            model: str = llm.HAIKU, budget: Budget | None = None) -> Outcome:
    """Process one stored invoice. Safe to re-run (a retry): model calls are served from the
    cache, results are overwritten, and audit entries carry the attempt number.

    Raises extraction.ExtractionError for a bad document (the caller fails the job for good)
    and BudgetExceeded when there's no money left (the caller pauses the invoice)."""
    audit = Audit(conn, invoice_id, job)
    pdf = conn.execute("SELECT pdf FROM invoices WHERE id = %s", (invoice_id,)).fetchone()["pdf"]
    conn.execute("UPDATE invoices SET status = 'processing' WHERE id = %s", (invoice_id,))
    audit("system", "processing_started")

    ex = extraction.extract(conn, bytes(pdf), invoice_id=invoice_id, model=model, job=job,
                            budget=budget)
    audit(f"model:{model}", "extracted", {
        "cost_usd": ex.cost_usd, "cached": ex.cached, "latency_ms": ex.latency_ms,
        "low_confidence": ex.low_confidence, "used_pdf": ex.used_pdf,
        "instructions_detected": ex.instructions_detected})

    injection = screen_text(extraction.pdf_text(bytes(pdf))) or (
        ex.instructions_text or "instructions detected by the model"
        if ex.instructions_detected else None)
    if injection:
        audit("system", "instructions_flagged", {"text": injection[:300]})

    inv = ex.invoice
    with conn.transaction():
        # Record this invoice's identity and check for duplicates atomically per
        # (vendor, number): of two copies processed concurrently, the second always sees
        # the first, so they can't both be approved.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     (f"{inv.vendor_gstin}|{inv.invoice_no.upper()}",))
        conn.execute("UPDATE invoices SET vendor_gstin = %s, vendor_name = %s, invoice_no = %s,"
                     " grand_total = %s, identified_at = coalesce(identified_at,"
                     " clock_timestamp()) WHERE id = %s",
                     (inv.vendor_gstin, inv.vendor_name, inv.invoice_no, inv.grand_total,
                      invoice_id))
        findings = run_rules(inv, load_context(conn, inv, invoice_id))
    audit("rules", "checked", {"findings": [f.code for f in findings]})

    rec = agent.review(conn, invoice_id=invoice_id, invoice=inv,
                       confidence=ex.confidence.model_dump(), findings=findings, model=model,
                       job=job, budget=budget,
                       on_step=lambda e, d: audit(f"model:{model}", e, d))
    audit(f"model:{model}", "recommended", {
        "recommendation": rec.recommendation, "confidence": rec.confidence,
        "cited": rec.cited_clauses, "dropped_citations": rec.dropped_citations,
        "steps": rec.steps, "cost_usd": rec.cost_usd})

    out = finalize(findings, ex.low_confidence, injection, rec)
    cost = ex.cost_usd + rec.cost_usd
    conn.execute("""
        UPDATE invoices SET status = %s, decision = %s, extraction = %s, findings = %s,
               agent = %s, error = NULL, cost_usd = cost_usd + %s, model_cost_usd = %s,
               latency_ms = %s, processed_at = now()
        WHERE id = %s""",
        (out.status, out.decision,
         Jsonb({"invoice": inv.model_dump(mode="json"), "confidence": ex.confidence.model_dump(),
                "instructions_detected": ex.instructions_detected or bool(injection),
                "instructions_text": injection}),
         Jsonb([f.model_dump() for f in findings]),
         Jsonb(rec.model_dump(mode="json")), cost, ex.list_cost_usd + rec.list_cost_usd,
         ex.latency_ms + rec.latency_ms, invoice_id))
    if out.status == "in_review":
        conn.execute("""INSERT INTO reviews (invoice_id, reason, recommended) VALUES (%s, %s, %s)
                        ON CONFLICT (invoice_id) DO UPDATE SET reason = excluded.reason,
                            recommended = excluded.recommended
                        WHERE reviews.status = 'pending'""",
                     (invoice_id, out.reason, out.decision))
    audit("system", "decided", {"decision": out.decision, "status": out.status,
                                "reason": out.reason, "total_cost_usd": cost})
    return out
