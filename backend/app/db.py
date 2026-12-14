"""Database setup: DurableQ's schema, ours, and the seeded master data."""

import json
import os
from importlib.resources import files
from pathlib import Path

import psycopg
from durableq.migrate import migrate as migrate_durableq

# durableq.db reads DATABASE_URL too, so one variable configures both.
LOCAL_URL = "postgresql://gstpilot:gstpilot@localhost:5434/gstpilot"
os.environ.setdefault("DATABASE_URL", LOCAL_URL)
DATABASE_URL = os.environ["DATABASE_URL"]
MASTER = Path(__file__).resolve().parents[2] / "data" / "master.json"


def init_db(conn: psycopg.Connection) -> None:
    migrate_durableq(conn)
    with conn.transaction():
        conn.execute(files("app").joinpath("schema.sql").read_text())


def seed(conn: psycopg.Connection, master_path: Path = MASTER) -> None:
    """Load vendors, POs and GRNs. Idempotent: existing rows are left alone."""
    m = json.loads(master_path.read_text())
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("INSERT INTO buyer_gstins VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (m["buyer"]["gstin"], m["buyer"]["name"]))
        cur.executemany(
            "INSERT INTO vendors (gstin, name, state_code) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            [(v["gstin"], v["name"], v["state_code"]) for v in m["vendors"]])
        for po in m["purchase_orders"]:
            cur.execute("INSERT INTO purchase_orders VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (po["po_no"], po["vendor_gstin"], po["po_date"]))
            cur.executemany(
                "INSERT INTO po_lines VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                [(po["po_no"], ln["line_no"], ln["item"], ln["hsn"], ln["unit"], ln["qty"],
                  ln["rate"], ln["gst_rate"]) for ln in po["lines"]])
        for g in m["grns"]:
            cur.execute("INSERT INTO grns VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (g["grn_no"], g["po_no"], g["received_date"]))
            cur.executemany("INSERT INTO grn_lines VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                            [(g["grn_no"], ln["po_line_no"], ln["qty_received"])
                             for ln in g["lines"]])
