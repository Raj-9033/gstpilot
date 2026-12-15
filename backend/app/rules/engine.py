"""Deterministic checks: GSTINs, tax type and amounts, 3-way match, duplicates, vendor master.

`check()` is pure: it takes the extracted invoice plus the facts it needs from our records
(`Context`) and returns findings. Fetching those facts is app.rules.context's job. The
policy clause for each check is in data/policy.md.
"""

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from app.models import Finding, Invoice, Line
from app.rules import gstin

PAISE = Decimal("0.01")
ROUNDING_TOLERANCE = Decimal("1.00")  # AP-2.5 / AP-2.6, per line and per invoice
PRICE_TOLERANCE_PCT = Decimal("0.02")  # AP-3.3: 2% or ₹1 per unit, whichever is larger
PRICE_TOLERANCE_ABS = Decimal("1.00")
APPROVAL_LIMIT = Decimal("500000")  # AP-4.1
REJECT_CODES = {"DUPLICATE_INVOICE", "UNKNOWN_VENDOR"}  # AP-5.1, AP-5.2


@dataclass
class PoLine:
    line_no: int
    hsn: str
    qty: Decimal
    rate: Decimal
    gst_rate: Decimal
    received: Decimal  # sum over GRNs for this PO line
    invoiced_before: Decimal = Decimal(0)  # on earlier, not rejected invoices (AP-3.4, AP-3.6)
    invoiced_on: tuple[str, ...] = ()  # those invoices' ids, to explain the finding


@dataclass
class Context:
    buyer_gstins: set[str]
    vendor_known: bool  # vendor GSTIN is in the active vendor master
    po_vendor_gstin: str | None = None  # None: PO not found
    po_lines: list[PoLine] = field(default_factory=list)
    duplicate_of: str | None = None  # id of an earlier invoice with the same vendor + number


def r2(x: Decimal) -> Decimal:
    return x.quantize(PAISE, rounding=ROUND_HALF_UP)


def expected_tax(line: Line, intra: bool) -> Decimal:
    """AP-2.4: per line, per tax head, half-up to the paisa."""
    if intra:
        return 2 * r2(line.taxable_value * line.gst_rate / 200)
    return r2(line.taxable_value * line.gst_rate / 100)


def match_po_line(line: Line, po_lines: list[PoLine], index: int) -> PoLine | None:
    """Match by HSN; if the PO has the HSN more than once (or not at all), by position."""
    same = [p for p in po_lines if p.hsn == line.hsn]
    if len(same) == 1:
        return same[0]
    if same and index < len(po_lines) and po_lines[index].hsn == line.hsn:
        return po_lines[index]
    return None


def check(inv: Invoice, ctx: Context) -> list[Finding]:
    f: list[Finding] = []

    def add(code, severity, fld, expected=None, actual=None, clause=""):
        f.append(Finding(code=code, severity=severity, field=fld, clause=clause,
                         expected=None if expected is None else str(expected),
                         actual=None if actual is None else str(actual)))

    # --- GSTINs (AP-2.1, AP-2.2)
    vendor_ok = gstin.is_valid(inv.vendor_gstin)
    if not vendor_ok:
        add("GSTIN_INVALID", "error", "vendor_gstin", "valid format and check character",
            inv.vendor_gstin, "AP-2.1")
    if inv.buyer_gstin not in ctx.buyer_gstins:
        add("BUYER_GSTIN_MISMATCH", "error", "buyer_gstin", " / ".join(sorted(ctx.buyer_gstins)),
            inv.buyer_gstin, "AP-2.2")

    # --- Tax type (AP-2.3): intra-state iff vendor state == place of supply
    pos = inv.place_of_supply or gstin.state_code(inv.buyer_gstin)
    intra = gstin.state_code(inv.vendor_gstin) == pos
    charged_cgst_sgst = any(ln.cgst or ln.sgst for ln in inv.lines)
    charged_igst = any(ln.igst for ln in inv.lines)
    if (intra and charged_igst) or (not intra and charged_cgst_sgst):
        actual = ("mixed" if charged_igst and charged_cgst_sgst
                  else "IGST" if charged_igst else "CGST+SGST")
        add("TAX_TYPE_MISMATCH", "error", "tax_type", "CGST+SGST" if intra else "IGST", actual,
            "AP-2.3")

    # --- Line arithmetic and tax amounts (AP-2.4, AP-2.5)
    for i, ln in enumerate(inv.lines):
        taxable = r2(ln.qty * ln.rate)
        if abs(taxable - ln.taxable_value) > ROUNDING_TOLERANCE:
            add("LINE_TOTAL_MISMATCH", "error", f"lines[{i}].taxable_value", taxable,
                ln.taxable_value, "AP-2.4")
        # Expected tax for the type actually charged: a wrong type is reported once above.
        charged_intra = bool(ln.cgst or ln.sgst) or (not ln.igst and intra)
        stated = ln.cgst + ln.sgst + ln.igst
        exp = expected_tax(ln, charged_intra)
        if abs(stated - exp) > ROUNDING_TOLERANCE:
            add("TAX_AMOUNT_MISMATCH", "error", f"lines[{i}].tax", exp, stated, "AP-2.5")

    # --- Totals (AP-2.6)
    sums = {k: sum((getattr(ln, k) for ln in inv.lines), Decimal(0))
            for k in ("taxable_value", "cgst", "sgst", "igst")}
    exp_total = sum(sums.values(), Decimal(0))
    if abs(inv.grand_total - exp_total) > ROUNDING_TOLERANCE:
        add("TOTAL_MISMATCH", "error", "grand_total", exp_total, inv.grand_total, "AP-2.6")

    # --- Vendor master (AP-5.2). An invalid GSTIN can't be looked up: reported above instead.
    if vendor_ok and not ctx.vendor_known:
        add("UNKNOWN_VENDOR", "error", "vendor_gstin", "vendor in master", inv.vendor_gstin,
            "AP-5.2")

    # --- 3-way match (AP-3)
    if ctx.po_vendor_gstin is None:
        add("PO_NOT_FOUND", "error", "po_no", "existing PO", inv.po_no, "AP-3.1")
    else:
        if vendor_ok and ctx.po_vendor_gstin != inv.vendor_gstin:
            add("VENDOR_PO_MISMATCH", "error", "vendor_gstin", ctx.po_vendor_gstin,
                inv.vendor_gstin, "AP-3.2")
        billed: dict[int, tuple[int, Decimal]] = {}  # PO line -> (first invoice line, qty)
        for i, ln in enumerate(inv.lines):
            po = match_po_line(ln, ctx.po_lines, i)
            if po is None:
                add("LINE_NOT_ON_PO", "error", f"lines[{i}]", "a PO line with this HSN",
                    ln.hsn, "AP-3.1")
                continue
            limit = po.rate + max(po.rate * PRICE_TOLERANCE_PCT, PRICE_TOLERANCE_ABS)
            if ln.rate > limit:
                add("PRICE_MISMATCH", "error", f"lines[{i}].rate", po.rate, ln.rate, "AP-3.3")
            if ln.gst_rate != po.gst_rate:
                add("GST_RATE_MISMATCH", "error", f"lines[{i}].gst_rate", po.gst_rate,
                    ln.gst_rate, "AP-2.7")
            first, qty = billed.get(po.line_no, (i, Decimal(0)))
            billed[po.line_no] = (first, qty + ln.qty)
        # Quantities per PO line: all lines of this invoice that bill it, plus what earlier
        # invoices already billed. A duplicate is reported as a duplicate instead (one root
        # cause, one finding).
        by_no = {p.line_no: p for p in ctx.po_lines}
        for line_no, (i, qty) in billed.items():
            po = by_no[line_no]
            before = Decimal(0) if ctx.duplicate_of else po.invoiced_before
            if qty + before > po.qty:
                add("QTY_EXCEEDS_PO", "error", f"lines[{i}].qty",
                    remaining(po.qty, before, po.invoiced_on, "ordered"), qty, "AP-3.5")
            if qty + before > po.received:
                add("QTY_EXCEEDS_GRN", "error", f"lines[{i}].qty",
                    remaining(po.received, before, po.invoiced_on, "received"), qty, "AP-3.4")

    # --- Duplicates (AP-5.1)
    if ctx.duplicate_of:
        add("DUPLICATE_INVOICE", "error", "invoice_no", f"first seen as {ctx.duplicate_of}",
            inv.invoice_no, "AP-5.1")

    # --- Approval threshold (AP-4.1): not an error, but a person must approve.
    if inv.grand_total > APPROVAL_LIMIT:
        add("ABOVE_APPROVAL_LIMIT", "info", "grand_total", f"<= {APPROVAL_LIMIT}",
            inv.grand_total, "AP-4.1")
    return f


def remaining(total: Decimal, before: Decimal, invoiced_on: tuple[str, ...], what: str) -> str:
    """The quantity limit for a finding. When earlier invoices used part of it, say so:
    "0 remaining" alone reads like a data error to a reviewer."""
    if not before:
        return str(total)
    on = f" on {', '.join(invoiced_on)}" if invoiced_on else ""

    def n(x: Decimal) -> str:  # 2.000 -> 2, 2.500 -> 2.5
        return f"{x.normalize():f}"

    return f"{n(total - before)} remaining ({what} {n(total)}, already invoiced {n(before)}{on})"


def decide(findings: list[Finding], low_confidence: bool = False,
           flagged: bool = False) -> str:
    """AP-6.1 outcome from facts alone. `flagged`: something (e.g. instruction-like text,
    AP-6.3) needs a person even though no rule failed."""
    codes = {x.code for x in findings}
    if codes & REJECT_CODES:
        return "reject"
    if codes or low_confidence or flagged:
        return "hold"
    return "approve"
