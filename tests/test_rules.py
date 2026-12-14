"""Rules engine: one test per check on a hand-built invoice, then every labelled invoice."""

import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.models import Invoice, Line
from app.rules.context import load_context
from app.rules.engine import Context, PoLine, check, decide

VENDOR, BUYER = "27AAPFU0939F1ZV", "29AAGCB7383J1Z4"  # Maharashtra vendor, Karnataka buyer


def inv(**kw) -> Invoice:
    line = Line(description="Bolt", hsn="7318", qty=D(10), rate=D("100.00"),
                taxable_value=D("1000.00"), gst_rate=D(18), igst=D("180.00"))
    base = dict(vendor_name="V", vendor_gstin=VENDOR, buyer_gstin=BUYER, invoice_no="V/1",
                invoice_date="2026-10-01", po_no="PO-1", lines=[line],
                taxable_total=D("1000.00"), igst_total=D("180.00"), grand_total=D("1180.00"))
    lines = kw.pop("line", None)
    if lines:
        base["lines"] = [line.model_copy(update=lines)]
    base.update(kw)
    return Invoice(**base)


def ctx(**kw) -> Context:
    base = dict(buyer_gstins={BUYER}, vendor_known=True, po_vendor_gstin=VENDOR,
                po_lines=[PoLine(1, "7318", D(10), D("100.00"), D(18), received=D(10))])
    base.update(kw)
    return Context(**base)


def codes(i, c=None):
    return [f.code for f in check(i, c or ctx())]


def test_clean_invoice_has_no_findings_and_is_approved():
    assert codes(inv()) == []
    assert decide(check(inv(), ctx())) == "approve"


def test_invalid_vendor_gstin_skips_vendor_lookup():
    bad = VENDOR[:14] + "A"
    assert codes(inv(vendor_gstin=bad), ctx(vendor_known=False)) == ["GSTIN_INVALID"]


def test_buyer_gstin_must_be_ours():
    assert codes(inv(buyer_gstin=VENDOR)) == ["BUYER_GSTIN_MISMATCH", "TAX_TYPE_MISMATCH"]


def test_cgst_sgst_on_inter_state_supply():
    i = inv(line={"igst": D(0), "cgst": D(90), "sgst": D(90)}, igst_total=D(0),
            cgst_total=D(90), sgst_total=D(90))
    found = check(i, ctx())
    assert [f.code for f in found] == ["TAX_TYPE_MISMATCH"]
    assert (found[0].expected, found[0].actual) == ("IGST", "CGST+SGST")


def test_igst_on_intra_state_supply():
    intra_vendor = "29" + VENDOR[2:14]
    from app.rules.gstin import check_char
    v = intra_vendor + check_char(intra_vendor)
    assert codes(inv(vendor_gstin=v), ctx(po_vendor_gstin=v)) == ["TAX_TYPE_MISMATCH"]


def test_tax_amount_rounding_tolerance():
    assert codes(inv(line={"igst": D("180.99")}, grand_total=D("1180.99"))) == []
    assert codes(inv(line={"igst": D("120.00")}, grand_total=D("1120.00"))) == [
        "TAX_AMOUNT_MISMATCH"]


def test_line_arithmetic_and_total():
    assert codes(inv(line={"taxable_value": D("1100.00"), "igst": D("198.00")},
                     grand_total=D("1298.00"))) == ["LINE_TOTAL_MISMATCH"]
    assert codes(inv(grand_total=D("1250.00"))) == ["TOTAL_MISMATCH"]


@pytest.mark.parametrize("rate,flag", [("102.00", False), ("102.01", True), ("99.00", False)])
def test_price_tolerance_two_percent(rate, flag):
    r = D(rate)
    i = inv(line={"rate": r, "taxable_value": r * 10, "igst": (r * 10 * D("0.18")).quantize(
        D("0.01"))})
    i.grand_total = i.lines[0].taxable_value + i.lines[0].igst
    assert ("PRICE_MISMATCH" in codes(i)) == flag


def test_price_tolerance_one_rupee_floor_for_cheap_items():
    c = ctx(po_lines=[PoLine(1, "7318", D(10), D("10.00"), D(18), received=D(10))])
    i = inv(line={"rate": D("10.90"), "taxable_value": D("109.00"), "igst": D("19.62")},
            grand_total=D("128.62"))
    assert codes(i, c) == []  # 9% over, but under ₹1 per unit


def test_quantity_against_grn_and_po():
    c = ctx(po_lines=[PoLine(1, "7318", D(10), D("100.00"), D(18), received=D(6))])
    assert codes(inv(), c) == ["QTY_EXCEEDS_GRN"]
    c = ctx(po_lines=[PoLine(1, "7318", D(8), D("100.00"), D(18), received=D(10))])
    assert codes(inv(), c) == ["QTY_EXCEEDS_PO"]


def test_po_problems():
    assert codes(inv(po_no=None), ctx(po_vendor_gstin=None, po_lines=[])) == ["PO_NOT_FOUND"]
    assert codes(inv(), ctx(po_vendor_gstin="29AAGCB7383J1Z4")) == ["VENDOR_PO_MISMATCH"]
    assert codes(inv(line={"hsn": "9999"})) == ["LINE_NOT_ON_PO"]
    assert codes(inv(line={"gst_rate": D(12), "igst": D(120)}, grand_total=D(1120))) == [
        "GST_RATE_MISMATCH"]


def test_unknown_vendor_and_duplicate_are_rejected():
    f = check(inv(), ctx(vendor_known=False))
    assert [x.code for x in f] == ["UNKNOWN_VENDOR"] and decide(f) == "reject"
    f = check(inv(), ctx(duplicate_of="INV-001"))
    assert [x.code for x in f] == ["DUPLICATE_INVOICE"] and decide(f) == "reject"


def test_approval_limit_holds_even_when_clean():
    big = inv(line={"qty": D(5000), "taxable_value": D(500000), "igst": D(90000)},
              grand_total=D(590000))
    c = ctx(po_lines=[PoLine(1, "7318", D(5000), D("100.00"), D(18), received=D(5000))])
    f = check(big, c)
    assert [x.code for x in f] == ["ABOVE_APPROVAL_LIMIT"] and decide(f) == "hold"


def test_low_confidence_or_flag_holds_a_clean_invoice():
    assert decide([], low_confidence=True) == "hold"
    assert decide([], flagged=True) == "hold"


def test_every_finding_cites_a_policy_clause():
    policy = (Path(__file__).resolve().parents[1] / "data" / "policy.md").read_text()
    i = inv(vendor_gstin="27AAPFU0939F1ZA", buyer_gstin=VENDOR, grand_total=D(999999),
            line={"rate": D(500), "qty": D(99), "hsn": "7318"})
    for f in check(i, ctx(vendor_known=False, duplicate_of="X", po_lines=[
            PoLine(1, "7318", D(1), D(1), D(5), received=D(0))])):
        assert f"**{f.clause} " in policy, f.code


# ---- Every labelled invoice, with perfect extraction (the ground truth): the rules alone
# must produce exactly the planted findings and the expected decision.

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels.json").read_text())


def test_rules_on_ground_truth_match_labels(conn):
    conn.execute("TRUNCATE invoices CASCADE")
    for label in LABELS:  # in order: a duplicate's original is processed first
        i = Invoice.model_validate(label["invoice"])
        conn.execute("INSERT INTO invoices (id, sha256, source, filename, pdf, vendor_gstin,"
                     " invoice_no, identified_at) VALUES (%s, %s, 'sample', '', '', %s, %s,"
                     " clock_timestamp())",
                     (label["id"], label["id"], i.vendor_gstin, i.invoice_no))
        found = check(i, load_context(conn, i, label["id"]))
        assert sorted(f.code for f in found) == sorted(label["expected_findings"]), label["id"]
        flagged = label["kind"] == "injection"  # held by the injection screen (M4), not a rule
        assert decide(found, flagged=flagged) == label["expected_decision"], label["id"]
    conn.rollback()
