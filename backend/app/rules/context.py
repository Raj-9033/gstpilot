"""Fetch the facts the rules need (vendor master, PO, GRN totals, duplicates) from Postgres."""

import psycopg

from app.models import Invoice
from app.rules.engine import Context, PoLine


def load_context(conn: psycopg.Connection, inv: Invoice, invoice_id: str) -> Context:
    buyers = {r["gstin"] for r in conn.execute("SELECT gstin FROM buyer_gstins")}
    known = conn.execute("SELECT 1 FROM vendors WHERE gstin = %s AND active",
                         (inv.vendor_gstin,)).fetchone() is not None
    ctx = Context(buyer_gstins=buyers, vendor_known=known)

    po = conn.execute("SELECT vendor_gstin FROM purchase_orders WHERE po_no = %s",
                      (inv.po_no,)).fetchone() if inv.po_no else None
    if po:
        ctx.po_vendor_gstin = po["vendor_gstin"]
        rows = conn.execute("""
            SELECT l.line_no, l.hsn, l.qty, l.rate, l.gst_rate,
                   coalesce(sum(gl.qty_received), 0) AS received
            FROM po_lines l
            LEFT JOIN grns g ON g.po_no = l.po_no
            LEFT JOIN grn_lines gl ON gl.grn_no = g.grn_no AND gl.po_line_no = l.line_no
            WHERE l.po_no = %s
            GROUP BY l.line_no, l.hsn, l.qty, l.rate, l.gst_rate
            ORDER BY l.line_no""", (inv.po_no,)).fetchall()
        ctx.po_lines = [PoLine(**r) for r in rows]

    # AP-5.1: an invoice with the same vendor and number was recorded *before* this one.
    # The caller records identified_at under an advisory lock on (vendor, number), so of
    # two copies processed at the same time exactly one is the duplicate, and reprocessing
    # the original never turns it into a duplicate of its own copy.
    dup = conn.execute("""
        SELECT id FROM invoices
        WHERE vendor_gstin = %s AND upper(invoice_no) = upper(%s) AND id <> %s
          AND status <> 'failed' AND identified_at <
              coalesce((SELECT identified_at FROM invoices WHERE id = %s), 'infinity')
        ORDER BY identified_at LIMIT 1""",
        (inv.vendor_gstin, inv.invoice_no, invoice_id, invoice_id)).fetchone()
    ctx.duplicate_of = dup["id"] if dup else None
    return ctx
