"""Database setup: DurableQ's schema, ours, and the seeded master data."""

import json
import os
from importlib.resources import files
from pathlib import Path

import psycopg
from durableq.migrate import migrate as migrate_durableq
from psycopg.types.json import Jsonb

# durableq.db reads DATABASE_URL too, so one variable configures both.
LOCAL_URL = "postgresql://gstpilot:gstpilot@localhost:5434/gstpilot"
os.environ.setdefault("DATABASE_URL", LOCAL_URL)
DATABASE_URL = os.environ["DATABASE_URL"]
ROOT = Path(__file__).resolve().parents[2]
MASTER = ROOT / "data" / "master.json"
# Model responses for the sample invoices, committed to the repo: the demo and anyone
# re-running the eval get them for $0, and the numbers can be reproduced without a key.
LLM_CACHE = ROOT / "data" / "llm_cache.jsonl"
CACHE_COLUMNS = ("cache_key", "purpose", "invoice_id", "model", "prompt_version",
                 "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                 "cost_usd", "latency_ms", "response", "created_at")


def init_db(conn: psycopg.Connection) -> None:
    migrate_durableq(conn)
    with conn.transaction():
        # Instances booting together would race on CREATE ... IF NOT EXISTS: one at a time.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('gstpilot.schema'))")
        conn.execute(files("app").joinpath("schema.sql").read_text())


def seed(conn: psycopg.Connection, master_path: Path = MASTER) -> None:
    """Load vendors, POs and GRNs. Idempotent upsert: when master.json changes, the
    database follows it (the file is the source of truth for this synthetic master data)."""
    m = json.loads(master_path.read_text())
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("INSERT INTO buyer_gstins VALUES (%s, %s) ON CONFLICT (gstin)"
                    " DO UPDATE SET name = excluded.name",
                    (m["buyer"]["gstin"], m["buyer"]["name"]))
        cur.executemany(
            "INSERT INTO vendors (gstin, name, state_code) VALUES (%s, %s, %s)"
            " ON CONFLICT (gstin) DO UPDATE SET name = excluded.name,"
            " state_code = excluded.state_code",
            [(v["gstin"], v["name"], v["state_code"]) for v in m["vendors"]])
        for po in m["purchase_orders"]:
            cur.execute("INSERT INTO purchase_orders VALUES (%s, %s, %s) ON CONFLICT (po_no)"
                        " DO UPDATE SET vendor_gstin = excluded.vendor_gstin,"
                        " po_date = excluded.po_date",
                        (po["po_no"], po["vendor_gstin"], po["po_date"]))
            cur.execute("DELETE FROM po_lines WHERE po_no = %s", (po["po_no"],))
            cur.executemany(
                "INSERT INTO po_lines VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [(po["po_no"], ln["line_no"], ln["item"], ln["hsn"], ln["unit"], ln["qty"],
                  ln["rate"], ln["gst_rate"]) for ln in po["lines"]])
        for g in m["grns"]:
            cur.execute("INSERT INTO grns VALUES (%s, %s, %s) ON CONFLICT (grn_no)"
                        " DO UPDATE SET po_no = excluded.po_no,"
                        " received_date = excluded.received_date",
                        (g["grn_no"], g["po_no"], g["received_date"]))
            cur.execute("DELETE FROM grn_lines WHERE grn_no = %s", (g["grn_no"],))
            cur.executemany("INSERT INTO grn_lines VALUES (%s, %s, %s)",
                            [(g["grn_no"], ln["po_line_no"], ln["qty_received"])
                             for ln in g["lines"]])


def load_llm_cache(conn: psycopg.Connection, path: Path = LLM_CACHE) -> int:
    if not path.exists():
        return 0
    rows = [json.loads(line) for line in path.read_text().splitlines() if line]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO llm_calls ({', '.join(CACHE_COLUMNS)}) VALUES"
            f" ({', '.join(['%s'] * len(CACHE_COLUMNS))}) ON CONFLICT (cache_key) DO NOTHING",
            [tuple(Jsonb(r[c]) if c == "response" else r[c] for c in CACHE_COLUMNS)
             for r in rows])
    return len(rows)


def export_llm_cache(conn: psycopg.Connection, path: Path = LLM_CACHE) -> int:
    """Write every cached response for the sample invoices (INV-*) to the repo file."""
    rows = conn.execute(f"SELECT {', '.join(CACHE_COLUMNS)} FROM llm_calls"
                        " WHERE invoice_id LIKE 'INV-%%' ORDER BY id").fetchall()
    path.write_text("".join(json.dumps(dict(zip(CACHE_COLUMNS, r, strict=True)), default=str,
                                       sort_keys=True) + "\n" for r in rows))
    return len(rows)
