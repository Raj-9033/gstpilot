"""Cost guard for the public demo: model spend can never exceed what the owner allows.

Two layers, because they protect different things:

1. **Before enqueue** (`admit_upload`, in the API request): cheap rejections that keep
   strangers out of the queue. Per-IP limits, using DurableQ's Postgres token buckets, and
   "is there any budget left today?". This check is advisory: it can't know the real cost.
2. **Inside the job** (`Budget`, wrapped around every model call): the real guard. Before a
   call it atomically *reserves* a pessimistic estimate against the daily cap and the lifetime
   cap. After the call it settles the reservation to the actual cost. Only the job knows the
   real cost, and retries and agent steps happen there, so this is the check that holds under
   concurrency and partial failures.

A cached response (a sample invoice, or a re-upload of the same file) costs $0 and never
touches the budget.
"""

import os
from decimal import Decimal

import psycopg
from durableq import ratelimit

DAILY_CAP_USD = Decimal(os.environ.get("DAILY_CAP_USD", "0.05"))  # public demo default
TOTAL_CAP_USD = Decimal(os.environ.get("TOTAL_CAP_USD", "1.00"))  # lifetime, all callers
PER_IP_PER_MINUTE = 5
PER_IP_PER_DAY = 20
# Global limits, whatever the IP says: bound the queue and the stored PDFs (bytea on a
# free 0.5 GB database) even if per-IP limits were evaded.
MAX_QUEUED_UPLOADS = 10
MAX_UPLOADS_PER_DAY = 100


class BudgetExceeded(Exception):
    """No budget left: switch to demo mode instead of calling the model."""


def live_enabled() -> bool:
    """Live processing needs an API key in the environment (never stored in the DB)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def spent_today(conn: psycopg.Connection) -> Decimal:
    row = conn.execute("SELECT spent + reserved AS used FROM daily_spend WHERE day ="
                       " (now() AT TIME ZONE 'utc')::date").fetchone()
    return row["used"] if row else Decimal(0)


def ip_wait_seconds(conn: psycopg.Connection, ip: str) -> float:
    """0 if this IP may upload now, else seconds to wait. DurableQ's token buckets; a
    rejected take spends nothing."""
    wait = ratelimit.take(conn, f"ip-min:{ip}", 1, PER_IP_PER_MINUTE, PER_IP_PER_MINUTE / 60)
    if wait:
        return wait
    # ponytail: when the daily bucket rejects, the minute token above stays spent; harmless.
    return ratelimit.take(conn, f"ip-day:{ip}", 1, PER_IP_PER_DAY, PER_IP_PER_DAY / 86400)


def admit_upload(conn: psycopg.Connection, ip: str) -> tuple[bool, float, str]:
    """(allowed, retry_after_seconds, reason) for a live upload from this IP."""
    if not live_enabled():
        return False, 0, "Live processing is off (no API key configured): demo mode only."
    if spent_today(conn) >= DAILY_CAP_USD:
        return False, 0, "Today's live budget is used up: demo mode until tomorrow (UTC)."
    load = conn.execute("""
        SELECT count(*) FILTER (WHERE status IN ('queued', 'processing')) AS queued,
               count(*) FILTER (WHERE created_at > now() - interval '1 day') AS today
        FROM invoices WHERE source = 'upload'""").fetchone()
    if load["queued"] >= MAX_QUEUED_UPLOADS or load["today"] >= MAX_UPLOADS_PER_DAY:
        return False, 0, "Live processing is busy right now: please try again later."
    wait = ip_wait_seconds(conn, ip)
    if wait > 0:
        return False, wait, "Too many uploads from your address. Please try again later."
    return True, 0, ""


class Budget:
    """Reserve-then-settle around one model call. Use as `llm.call(..., budget=Budget(conn))`."""

    def __init__(self, conn: psycopg.Connection, daily_cap: Decimal | None = None,
                 total_cap: Decimal | None = None):
        self.conn = conn
        self.daily_cap = DAILY_CAP_USD if daily_cap is None else daily_cap
        self.total_cap = TOTAL_CAP_USD if total_cap is None else total_cap
        self.day = None  # the UTC day the reservation was made on

    def reserve(self, estimate: Decimal) -> None:
        if not live_enabled():
            raise BudgetExceeded("live processing is off (no API key configured)")
        with self.conn.transaction():
            self.day = self.conn.execute("INSERT INTO daily_spend (day) VALUES"
                                         " ((now() AT TIME ZONE 'utc')::date) ON CONFLICT (day)"
                                         " DO UPDATE SET day = excluded.day RETURNING day"
                                         ).fetchone()["day"]
            # The row lock on today's row serialises concurrent reservations.
            # Lifetime = all money spent + today's open reservations. A reservation left
            # on a past day by a killed process was never billed, so it doesn't count.
            row = self.conn.execute("""
                SELECT spent, reserved,
                       (SELECT coalesce(sum(spent), 0) FROM daily_spend) + reserved AS lifetime
                FROM daily_spend WHERE day = %s FOR UPDATE""", (self.day,)).fetchone()
            if row["spent"] + row["reserved"] + estimate > self.daily_cap:
                raise BudgetExceeded(f"daily cap ${self.daily_cap} reached")
            if row["lifetime"] + estimate > self.total_cap:
                raise BudgetExceeded(f"total cap ${self.total_cap} reached")
            self.conn.execute("UPDATE daily_spend SET reserved = reserved + %s WHERE day = %s",
                              (estimate, self.day))

    def settle(self, estimate: Decimal, actual: Decimal) -> None:
        """Replace the reservation with the real cost. Also called with actual=0 when the
        call failed before being billed."""
        with self.conn.transaction():
            self.conn.execute("UPDATE daily_spend SET reserved = greatest(reserved - %s, 0),"
                              " spent = spent + %s WHERE day = %s", (estimate, actual, self.day))
