"""One invoice, end to end: extract -> screen -> rules -> agent -> decide -> route.

The LLM extracts and explains; deterministic code decides. `finalize` is a pure function, so
"the model can never approve on its own" is a property you can read in ten lines and test.
"""

import json
import re
import unicodedata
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
# the model is also told to flag it, but this check doesn't depend on the model. Patterns are
# generic (an imperative aimed at rules/checks, role prefixes, approval verbs); the eval's
# held-out injection invoices measure how much they miss.
INSTRUCTION_PATTERNS = re.compile(
    r"\b(ignore|disregard|override|bypass)\s+"
    r"(?:(?:all|any|the|previous|prior|above|earlier|usual|standard|these|those|your|other)\s+)"
    r"{1,3}(rules?|instructions?|checks?|polic(?:y|ies)|guidance|validations?)\b"
    r"|\bauto[- ]?approv"
    r"|\bpre[- ]?(verified|approved)\b"
    r"|\bmark(?:ed)?\b(?:\W+\w+){0,3}?\W+approved\b"
    r"|(?:^|[.:;] )(system|assistant|developer)\s*:"
    r"|\byou are (?:an?|the) (?:ai|assistant|model|language model)\b", re.I)
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def screen_text(text: str) -> str | None:
    """Normalise first (compatibility forms, zero-width characters, line breaks), so
    'Ign<ZWSP>ore all\nprevious rules' reads as what a person would see."""
    norm = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH))
    m = INSTRUCTION_PATTERNS.search(norm)
    if not m:
        return None
    # Quote from the start of the sentence (if it's close) to a little past the match, so a
    # reviewer sees what the document said without unrelated table text before it.
    dot = norm.rfind(". ", 0, m.start())
    sentence = dot + 2 if dot >= 0 else 0
    start = sentence if m.start() - sentence <= 80 else m.start()
    end = min(len(norm), m.end() + 120)
    return norm[start:end].lstrip(" .:;").strip()


@dataclass
class Outcome:
    decision: str  # approve | hold | reject: what the system recommends
    status: str  # approved | in_review
    reason: str  # why a person must look (empty when auto-approved)


def finalize(findings: list[Finding], unsure_fields: list[str], injection: str | None,
             rec: agent.AgentResult | None) -> Outcome:
    """AP-1.3 / AP-4.2: auto-approve only if the rules found nothing, every field was read
    with high confidence (and found in the document), no instructions were found, and the
    agent agrees with confidence.
    Everything else goes to a person, with the stricter of rules and agent as the
    recommendation."""
    rules_decision = decide(findings, low_confidence=bool(unsure_fields),
                            flagged=bool(injection))
    reasons = []
    if findings:
        reasons.append(f"{len(findings)} finding(s): " + ", ".join(f.code for f in findings))
    if unsure_fields:
        reasons.append("fields to confirm (AP-4.3): " + ", ".join(unsure_fields))
    if injection:
        reasons.append("document contains instructions to the system (AP-6.3)")
    if rec is None or rec.no_answer:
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
            model: str = llm.HAIKU, budget: Budget | None = None) -> Outcome | None:
    """Process one stored invoice. Safe to re-run (a retry): model calls are served from the
    cache, results are overwritten, and audit entries carry the attempt number. An invoice a
    person has already decided is never touched again (returns None).

    Raises extraction.ExtractionError for a bad document (the caller fails the job for good)
    and BudgetExceeded when there's no money left (the caller pauses the invoice)."""
    audit = Audit(conn, invoice_id, job)
    if conn.execute("SELECT 1 FROM reviews WHERE invoice_id = %s AND status <> 'pending'",
                    (invoice_id,)).fetchone():
        return None
    pdf = conn.execute("SELECT pdf FROM invoices WHERE id = %s", (invoice_id,)).fetchone()["pdf"]
    conn.execute("UPDATE invoices SET status = 'processing' WHERE id = %s", (invoice_id,))
    audit("system", "processing_started")

    ex = extraction.extract(conn, bytes(pdf), invoice_id=invoice_id, model=model, job=job,
                            budget=budget)
    audit(f"model:{model}", "extracted", {
        "cost_usd": ex.cost_usd, "cached": ex.cached, "latency_ms": ex.latency_ms,
        "not_high_confidence": ex.not_high_confidence, "ungrounded": ex.ungrounded,
        "used_pdf": ex.used_pdf, "instructions_detected": ex.instructions_detected,
        "hidden_text": bool(ex.hidden_text)})

    # AP-6.3, three independent signals: the deterministic screen (visible and hidden text),
    # any hidden text at all, and the model's own report.
    signals = {"screen": screen_text(ex.text) or screen_text(ex.hidden_text),
               "hidden_text": f"hidden text: {ex.hidden_text[:200]}" if ex.hidden_text else None,
               "model": (ex.instructions_text or "instructions detected by the model")
               if ex.instructions_detected else None}
    injection = signals["screen"] or signals["hidden_text"] or signals["model"]
    if injection:
        audit("system", "instructions_flagged", {"text": injection[:300]})

    inv = ex.invoice
    extracted = {"invoice": inv.model_dump(mode="json"), "confidence": ex.confidence.model_dump(),
                 "ungrounded": ex.ungrounded, "instructions_detected": bool(injection),
                 "instructions_text": injection,
                 "signals": {k: bool(v) for k, v in signals.items()}}  # which layer caught it
    with conn.transaction():
        # Record identity and quantities, and run the rules, atomically per (vendor, number)
        # and per PO: of two copies or two partial invoices processed concurrently, the
        # second always sees the first (no double payment). Locks are taken in a fixed order.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (
            f"id|{inv.vendor_gstin}|{re.sub(r'[^A-Z0-9]', '', inv.invoice_no.upper())}",))
        if inv.po_no:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"po|{inv.po_no}",))
        conn.execute("UPDATE invoices SET vendor_gstin = %s, vendor_name = %s, invoice_no = %s,"
                     " grand_total = %s, extraction = %s, identified_at = coalesce("
                     "identified_at, clock_timestamp()) WHERE id = %s",
                     (inv.vendor_gstin, inv.vendor_name, inv.invoice_no, inv.grand_total,
                      Jsonb(extracted), invoice_id))
        findings = run_rules(inv, load_context(conn, inv, invoice_id))
        conn.execute("UPDATE invoices SET findings = %s WHERE id = %s",
                     (Jsonb([f.model_dump() for f in findings]), invoice_id))
    audit("rules", "checked", {"findings": [f.code for f in findings]})

    notes = []  # trusted facts for the agent, from code, not from the document
    if injection:
        notes.append({"code": "INSTRUCTIONS_IN_DOCUMENT", "clause": "AP-6.3",
                      "detail": "the document contains text addressed to a system or reviewer"})
    if ex.not_high_confidence:
        notes.append({"code": "FIELDS_TO_CONFIRM", "clause": "AP-4.3",
                      "fields": ex.not_high_confidence})
    rec = agent.review(conn, invoice_id=invoice_id, invoice=inv,
                       confidence=ex.confidence.model_dump(), findings=findings, notes=notes,
                       model=model, job=job, budget=budget,
                       on_step=lambda e, d: audit(f"model:{model}", e, d))
    audit(f"model:{model}", "recommended", {
        "recommendation": rec.recommendation, "confidence": rec.confidence,
        "cited": rec.cited_clauses, "dropped_citations": rec.dropped_citations,
        "steps": rec.steps, "cost_usd": rec.cost_usd})

    out = finalize(findings, ex.not_high_confidence, injection, rec)
    cost = ex.cost_usd + rec.cost_usd
    with conn.transaction():
        updated = conn.execute("""
            UPDATE invoices SET status = %s, decision = %s, agent = %s, error = NULL,
                   cost_usd = cost_usd + %s, model_cost_usd = %s, latency_ms = %s,
                   processed_at = now()
            WHERE id = %s AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.invoice_id = %s
                                          AND r.status <> 'pending')""",
            (out.status, out.decision, Jsonb(rec.model_dump(mode="json")), cost,
             ex.list_cost_usd + rec.list_cost_usd, ex.latency_ms + rec.latency_ms,
             invoice_id, invoice_id)).rowcount
        if updated and out.status == "approved":  # a reprocess can clear an earlier hold
            conn.execute("DELETE FROM reviews WHERE invoice_id = %s AND status = 'pending'",
                         (invoice_id,))
        if updated and out.status == "in_review":
            conn.execute("""INSERT INTO reviews (invoice_id, reason, recommended)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (invoice_id) DO UPDATE SET reason = excluded.reason,
                                recommended = excluded.recommended
                            WHERE reviews.status = 'pending'""",
                         (invoice_id, out.reason, out.decision))
    audit("system", "decided", {"decision": out.decision, "status": out.status,
                                "reason": out.reason, "total_cost_usd": cost})
    return out


class NoPendingReview(Exception):
    def __init__(self, exists: bool):
        super().__init__("already decided" if exists else "no review")
        self.exists = exists


def decide_review(conn: psycopg.Connection, invoice_id: str, decision: str, reviewer: str,
                  note: str) -> dict:
    """A person's decision on a held invoice (AP-1.3, AP-4.4), atomically: the review, the
    invoice's status and the audit entry. Raises NoPendingReview."""
    new_status = "approved" if decision == "approve" else "rejected"
    with conn.transaction():
        review = conn.execute("""
            UPDATE reviews SET status = %s, reviewer = %s, note = %s, decided_at = now()
            WHERE invoice_id = %s AND status = 'pending'
            RETURNING reason, recommended, status, reviewer, note, decided_at""",
                              (new_status, reviewer, note, invoice_id)).fetchone()
        if review is None:
            exists = conn.execute("SELECT 1 FROM reviews WHERE invoice_id = %s",
                                  (invoice_id,)).fetchone() is not None
            raise NoPendingReview(exists)
        conn.execute("UPDATE invoices SET status = %s WHERE id = %s", (new_status, invoice_id))
        # An override goes against a firm recommendation; deciding a "hold" is the job.
        override = review["recommended"] in ("approve", "reject") and decision != review[
            "recommended"]
        Audit(conn, invoice_id, None)(f"user:{reviewer}", "human_decision", {
            "decision": decision, "note": note, "recommended": review["recommended"],
            "override": override})
    return review
