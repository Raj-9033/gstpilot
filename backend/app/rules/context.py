"""Fetch the facts the rules need (vendor master, PO, GRN totals, duplicates) from Postgres."""


import psycopg

from app.models import Invoice
from app.rules.engine import Context, PoLine


def po_record(conn: psycopg.Connection, po_no: str) -> dict | None:
    """A purchase order with its lines, as our records hold it (for the agent and baseline)."""
    po = conn.execute("SELECT po_no, vendor_gstin, po_date FROM purchase_orders"
                      " WHERE po_no = %s", (po_no,)).fetchone()
    if not po:
        return None
    lines = conn.execute("SELECT line_no, item, hsn, unit, qty, rate, gst_rate FROM po_lines"
                         " WHERE po_no = %s ORDER BY line_no", (po_no,)).fetchall()
    return {**po, "lines": lines}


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
        # AP-3.6: what earlier invoices against this PO already billed, per HSN. Only the
        # PO's own vendor counts (a stranger quoting our PO number can't use up its
        # quantity), and not invoices that failed, were rejected or are duplicates. The
        # caller holds an advisory lock on the PO, so concurrent invoices see each other.
        # ponytail: netted per HSN, not per PO line; a PO with one HSN on two lines would
        # need the matched po_line_no stored with each invoice line.
        earlier = conn.execute("""
            SELECT ln->>'hsn' AS hsn, sum((ln->>'qty')::numeric) AS qty,
                   array_agg(DISTINCT i.id ORDER BY i.id) AS ids
            FROM invoices i, jsonb_array_elements(i.extraction->'invoice'->'lines') ln
            WHERE i.extraction->'invoice'->>'po_no' = %(po)s AND i.id <> %(id)s
              AND i.vendor_gstin = %(vendor)s
              AND i.status NOT IN ('failed', 'rejected')
              AND coalesce(i.decision, '') <> 'reject'
              AND NOT coalesce(i.findings @> '[{"code": "DUPLICATE_INVOICE"}]', false)
              AND i.identified_at <
                  coalesce((SELECT identified_at FROM invoices WHERE id = %(id)s), 'infinity')
            GROUP BY 1""", {"po": inv.po_no, "id": invoice_id,
                             "vendor": ctx.po_vendor_gstin}).fetchall()
        before = {r["hsn"]: r for r in earlier}
        for p in ctx.po_lines:
            if p.hsn in before:
                p.invoiced_before = before[p.hsn]["qty"]
                p.invoiced_on = tuple(before[p.hsn]["ids"])

    # AP-5.1: an invoice with the same vendor and number was recorded *before* this one.
    # The caller records identified_at under an advisory lock on (vendor, number), so of
    # two copies processed at the same time exactly one is the duplicate, and reprocessing
    # the original never turns it into a duplicate of its own copy.
    dup = conn.execute("""
        SELECT id FROM invoices
        WHERE vendor_gstin = %s AND id <> %s
          AND regexp_replace(upper(invoice_no), '[^A-Z0-9]', '', 'g') =
              regexp_replace(upper(%s), '[^A-Z0-9]', '', 'g')
          -- A paused original still counts: it resumes later, and must not be paid
          -- alongside its copy.
          AND status <> 'failed' AND identified_at <
              coalesce((SELECT identified_at FROM invoices WHERE id = %s), 'infinity')
        ORDER BY identified_at LIMIT 1""",
        (inv.vendor_gstin, invoice_id, inv.invoice_no, invoice_id)).fetchone()
    ctx.duplicate_of = dup["id"] if dup else None
    return ctx
