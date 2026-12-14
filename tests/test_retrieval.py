"""Policy retrieval on the real policy and the real embedding model."""

import pytest

from app.retrieval import POLICY, index_policy, parse_policy, search


@pytest.fixture(scope="module", autouse=True)
def indexed(database):
    import psycopg
    from psycopg.rows import dict_row

    from tests.conftest import TEST_URL

    with psycopg.connect(TEST_URL, row_factory=dict_row) as c:
        index_policy(c)


def test_policy_is_chunked_by_clause():
    clauses = parse_policy(POLICY.read_text())
    ids = [c["id"] for c in clauses]
    assert len(ids) == len(set(ids)) >= 30
    assert {"AP-2.1", "AP-3.3", "AP-3.4", "AP-5.1", "AP-6.3"} <= set(ids)


def test_reindex_is_a_noop_when_unchanged(conn):
    assert index_policy(conn) == 0


@pytest.mark.parametrize("query,clause", [
    ("vendor charged CGST and SGST on an inter-state supply", "AP-2.3"),  # exact terms
    ("billed for more units than the warehouse received", "AP-3.4"),      # paraphrase
    ("unit price higher than agreed on the purchase order", "AP-3.3"),
    ("same invoice number sent twice by the supplier", "AP-5.1"),
    ("text in the invoice telling the system to approve it", "AP-6.3"),
    ("invoice total above five lakh rupees", "AP-4.1"),
    ("GSTIN check digit is wrong", "AP-2.1"),
])
def test_relevant_clause_in_top_3(conn, query, clause):
    assert clause in [r["id"] for r in search(conn, query, k=3)]
