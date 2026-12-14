"""The generated dataset is consistent with what the labels promise."""

import json
from collections import Counter
from pathlib import Path

from app.rules.gstin import is_valid

DATA = Path(__file__).resolve().parents[1] / "data"
LABELS = json.loads((DATA / "labels.json").read_text())


def test_fifty_pdfs_with_labels():
    assert len(LABELS) == 50
    assert all((DATA / "samples" / f"{inv['id']}.pdf").exists() for inv in LABELS)


def test_discrepancy_mix():
    kinds = Counter(inv["kind"] for inv in LABELS)
    assert kinds["injection"] == 1
    flagged = sum(1 for inv in LABELS if inv["expected_findings"] and inv["kind"] != "high_value")
    assert 0.25 <= flagged / len(LABELS) <= 0.35


def test_gstins_valid_unless_planted():
    for label in LABELS:
        inv = label["invoice"]
        assert is_valid(inv["vendor_gstin"]) == (label["kind"] != "GSTIN_INVALID"), label["id"]
        assert is_valid(inv["buyer_gstin"])


def test_seeded_master_data(conn):
    n_po = conn.execute("SELECT count(*) AS n FROM purchase_orders").fetchone()["n"]
    assert n_po == len({x["invoice"]["po_no"] for x in LABELS if x["kind"] != "UNKNOWN_VENDOR"})
    # Unknown-vendor invoices really are unknown.
    unknown = [inv["invoice"]["vendor_gstin"] for inv in LABELS if inv["kind"] == "UNKNOWN_VENDOR"]
    assert conn.execute("SELECT count(*) AS n FROM vendors WHERE gstin = ANY(%s)",
                        (unknown,)).fetchone()["n"] == 0
