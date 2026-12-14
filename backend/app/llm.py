"""Every Claude call goes through `call()`: it returns a cached response when the exact same
request was paid for before, and otherwise calls the API, logs tokens and cost to `llm_calls`
and caches the response there.

The cache key is a hash of the whole request (model, system prompt, messages, tools, output
schema, limits), so a prompt change is a new key and re-running an eval never pays twice.
"""

import hashlib
import json
import os
import time
from dataclasses import dataclass
from decimal import Decimal

import anthropic
import psycopg
from psycopg.types.json import Jsonb

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"

# USD per million tokens: (input, output, cache read, 5-minute cache write), from
# platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-14). Haiku 5.5 prices are
# for prompts up to 100K tokens; ours are a few thousand (above 100K it costs 5x).
PRICES = {
    HAIKU: (Decimal("0.10"), Decimal("0.50"), Decimal("0.01"), Decimal("0.125")),
    SONNET: (Decimal("2.00"), Decimal("10.00"), Decimal("0.10"), Decimal("2.50")),
}
TOKENS_PER_PDF_PAGE = 3000  # documented ballpark for a page sent as a PDF document
MAX_PDF_PAGES = 3  # uploads are limited to 3 pages

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # Production: no SDK retries (DurableQ retries jobs with backoff). The eval runs long
        # serial loops and sets LLM_MAX_RETRIES so one 529 doesn't abort a whole task.
        _client = anthropic.Anthropic(max_retries=int(os.environ.get("LLM_MAX_RETRIES", 0)),
                                      timeout=60)
    return _client


@dataclass
class Result:
    message: dict  # the API response as JSON
    cost_usd: Decimal  # paid now: $0 when served from the cache
    list_cost_usd: Decimal  # what this call costs (paid once, when first made)
    latency_ms: int  # of the real API call, also when served from the cache
    cached: bool

    @property
    def text(self) -> str:
        return "".join(b["text"] for b in self.message["content"] if b["type"] == "text")


def cost(model: str, usage: dict) -> Decimal:
    inp, out, read, write = PRICES[model]
    return (Decimal(usage["input_tokens"]) * inp
            + Decimal(usage.get("cache_read_input_tokens") or 0) * read
            + Decimal(usage.get("cache_creation_input_tokens") or 0) * write
            + Decimal(usage["output_tokens"]) * out) / 1_000_000


def cache_key(request: dict) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()


def call(conn: psycopg.Connection, *, purpose: str, invoice_id: str | None,
         prompt_version: str, request: dict, job: dict | None = None,
         budget=None) -> Result:
    """`request` is the keyword arguments for client().messages.create (JSON-serialisable).
    `budget` (costguard.Budget) is used only on a cache miss: reserve an upper-bound
    estimate before the call (may raise BudgetExceeded), settle to the real cost after."""
    key = cache_key(request)
    hit = _cached(conn, key)
    if hit:
        return hit
    # One payer per request: a second run of the same job (e.g. after a lease expired)
    # waits here, then finds the first run's response in the cache instead of paying again.
    lock = conn.execute("SELECT hashtextextended(%s, 0) AS k", (key,)).fetchone()["k"]
    conn.execute("SELECT pg_advisory_lock(%s)", (lock,))
    try:
        hit = _cached(conn, key)
        if hit:
            return hit
        return _pay(conn, key, purpose=purpose, invoice_id=invoice_id,
                    prompt_version=prompt_version, request=request, job=job, budget=budget)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (lock,))


def _cached(conn: psycopg.Connection, key: str) -> Result | None:
    row = conn.execute("SELECT response, cost_usd, latency_ms FROM llm_calls WHERE cache_key = %s",
                       (key,)).fetchone()
    # Already paid for once: costs nothing now.
    return Result(row["response"], Decimal(0), row["cost_usd"], row["latency_ms"],
                  cached=True) if row else None


def _pay(conn, key, *, purpose, invoice_id, prompt_version, request, job, budget) -> Result:
    est = estimate(request)
    if budget:
        budget.reserve(est)
    t0 = time.monotonic()
    try:
        msg = client().messages.create(**request)
    except anthropic.APITimeoutError:
        if budget:
            budget.settle(est, est)  # may have been billed: count the estimate, never $0
        raise
    except BaseException:
        if budget:
            budget.settle(est, Decimal(0))  # rejected before running: not billed
        raise
    latency_ms = int((time.monotonic() - t0) * 1000)
    data = msg.to_dict()
    c = cost(request["model"], data["usage"])
    u = data["usage"]
    with conn.transaction():  # the response and its spend are recorded together, or neither
        conn.execute("""
            INSERT INTO llm_calls (cache_key, purpose, invoice_id, model, prompt_version,
                input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd,
                latency_ms, job_id, attempt, response)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (cache_key) DO NOTHING""",
            (key, purpose, invoice_id, request["model"], prompt_version, u["input_tokens"],
             u["output_tokens"], u.get("cache_read_input_tokens") or 0,
             u.get("cache_creation_input_tokens") or 0, c, latency_ms,
             job["id"] if job else None, job["attempts"] if job else None, Jsonb(data)))
        if budget:
            budget.settle(est, c)
    return Result(data, c, c, latency_ms, cached=False)


def estimate(request: dict) -> Decimal:
    """Upper-bound cost before calling, so a budget check never under-reserves: ~3
    characters per input token (digit-heavy JSON tokenises densely), every input token
    priced as a cache write (the dearest input rate), a PDF document as the maximum page
    count, plus max_tokens of output."""
    pdf_tokens, msgs = 0, []
    for m in request.get("messages", []):
        content = m["content"]
        if isinstance(content, list):
            docs = [b for b in content if isinstance(b, dict) and b.get("type") == "document"]
            pdf_tokens += len(docs) * TOKENS_PER_PDF_PAGE * MAX_PDF_PAGES
            content = [b for b in content if b not in docs]
        msgs.append(content)
    chars = len(json.dumps([request.get("system"), msgs, request.get("tools"),
                            request.get("output_config")], default=str))
    _, out, _, write = PRICES[request["model"]]
    tokens_in = Decimal(chars) / 3 + pdf_tokens
    return (tokens_in * write + Decimal(request["max_tokens"]) * out) / 1_000_000


def total_spend(conn: psycopg.Connection) -> Decimal:
    return conn.execute("SELECT coalesce(sum(cost_usd), 0) AS s FROM llm_calls").fetchone()["s"]
