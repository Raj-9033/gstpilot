"""Every Claude call goes through `call()`: it returns a cached response when the exact same
request was paid for before, and otherwise calls the API, logs tokens and cost to `llm_calls`
and caches the response there.

The cache key is a hash of the whole request (model, system prompt, messages, tools, output
schema, limits), so a prompt change is a new key and re-running an eval never pays twice.
"""

import hashlib
import json
import time
from dataclasses import dataclass
from decimal import Decimal

import anthropic
import psycopg
from psycopg.types.json import Jsonb

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"

# USD per million tokens: (input, output). From the official pricing page, Dec 2026; Haiku
# rates are for prompts up to 100K tokens (ours are ~2-6K). Cache reads 0.1x input, cache
# writes 1.25x input (5-minute TTL).
PRICES = {HAIKU: (Decimal("0.10"), Decimal("0.50")), SONNET: (Decimal("2.00"), Decimal("10.00"))}

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=0)  # retries are DurableQ's job (Retry/backoff)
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
    inp, out = PRICES[model]
    tokens_in = (Decimal(usage["input_tokens"])
                 + Decimal(usage.get("cache_read_input_tokens") or 0) * Decimal("0.1")
                 + Decimal(usage.get("cache_creation_input_tokens") or 0) * Decimal("1.25"))
    return (tokens_in * inp + Decimal(usage["output_tokens"]) * out) / 1_000_000


def cache_key(request: dict) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()


def call(conn: psycopg.Connection, *, purpose: str, invoice_id: str | None,
         prompt_version: str, request: dict, job: dict | None = None,
         budget=None) -> Result:
    """`request` is the keyword arguments for client().messages.create (JSON-serialisable).
    `budget` (costguard.Budget) is used only on a cache miss: reserve an upper-bound
    estimate before the call (may raise BudgetExceeded), settle to the real cost after."""
    key = cache_key(request)
    row = conn.execute("SELECT response, cost_usd, latency_ms FROM llm_calls WHERE cache_key = %s",
                       (key,)).fetchone()
    if row:
        # Already paid for once: costs nothing now.
        return Result(row["response"], Decimal(0), row["cost_usd"], row["latency_ms"],
                      cached=True)

    est = estimate(request)
    if budget:
        budget.reserve(est)
    t0 = time.monotonic()
    try:
        msg = client().messages.create(**request)
    except BaseException:
        if budget:
            budget.settle(est, Decimal(0))  # not billed: release the reservation
        raise
    latency_ms = int((time.monotonic() - t0) * 1000)
    data = msg.to_dict()
    c = cost(request["model"], data["usage"])
    if budget:
        budget.settle(est, c)
    u = data["usage"]
    with conn.transaction():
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
    return Result(data, c, c, latency_ms, cached=False)


def estimate(request: dict) -> Decimal:
    """Upper-bound cost before calling: ~4 characters per input token, plus max_tokens of
    output. Deliberately pessimistic, so a budget check never under-reserves."""
    chars = len(json.dumps([request.get("system"), request.get("messages"),
                            request.get("tools"), request.get("output_config")], default=str))
    inp, out = PRICES[request["model"]]
    return (Decimal(chars) / 4 * inp + Decimal(request["max_tokens"]) * out) / 1_000_000


def total_spend(conn: psycopg.Connection) -> Decimal:
    return conn.execute("SELECT coalesce(sum(cost_usd), 0) AS s FROM llm_calls").fetchone()["s"]
