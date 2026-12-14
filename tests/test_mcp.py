"""The MCP server end to end over its real Streamable HTTP app: JWT auth, then the tools.

No network: the test makes its own RSA key, serves the JWKS by patching PyJWKClient's fetch,
and mints tokens with pyjwt. Invoices go straight into the test database.
"""

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import mcp_server

ISSUER = "https://idp.test/"
AUDIENCE = "https://gstpilot.test/mcp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = {"keys": [{**jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True),
                  "kid": "k1", "use": "sig", "alg": "RS256"}]}


def token(key=KEY, **overrides) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "user-1", "azp": "claude",
              "iat": now, "exp": now + 300, "scope": "openid invoices:read"} | overrides
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key,
                      algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("MCP_JWKS_URL", "https://idp.test/.well-known/jwks.json")
    monkeypatch.setenv("MCP_ISSUER", ISSUER)
    monkeypatch.setenv("MCP_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("MCP_SERVER_URL", "http://localhost:8002/mcp")
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: JWKS)
    with TestClient(mcp_server.build_app(), base_url="http://localhost:8002") as c:
        yield c


def call(client, tool: str, bearer: str | None = None, **arguments):
    headers = {"Accept": "application/json, text/event-stream"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    return client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments}})


def result(resp) -> dict:
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def data(resp):
    r = result(resp)
    assert not r.get("isError"), r
    return r["structuredContent"]  # list-returning tools wrap it as {"result": [...]}


@pytest.fixture
def invoices(conn):
    for i, (inv_id, status, vendor, inv_no) in enumerate([
            ("INV-001", "in_review", "Deccan Fasteners Pvt Ltd", "DEC/2026/2316"),
            ("INV-002", "approved", "Kaveri Polymers", "KP-77")]):
        conn.execute("""
            INSERT INTO invoices (id, sha256, source, filename, pdf, status, vendor_gstin,
                                  vendor_name, invoice_no, grand_total, extraction, findings,
                                  agent, decision, created_at)
            VALUES (%s, %s, 'sample', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    now() - make_interval(mins => %s))""",
                     (inv_id, f"sha{i}", f"{inv_id}.pdf", b"%PDF-1.4 secret bytes", status,
                      f"29CAUPZ679{i}S1ZK", vendor, inv_no, "612345.10",
                      json.dumps({"invoice": {"invoice_no": inv_no}}),
                      json.dumps([{"code": "PRICE_MISMATCH", "clause": "AP-3.3"}]),
                      json.dumps({"recommendation": "hold", "confidence": 0.9,
                                  "explanation": "Rate above PO.", "cited_clauses": ["AP-3.3"],
                                  "steps": 3, "dropped_citations": []}),
                      "hold" if status == "in_review" else "approve", 10 - i))
    conn.execute("INSERT INTO reviews (invoice_id, reason, recommended) VALUES"
                 " ('INV-001', '1 finding: PRICE_MISMATCH', 'hold')")
    conn.commit()


# ---------------------------------------------------------------- auth

def test_no_token_is_401_with_resource_metadata(client):
    resp = call(client, "list_pending_reviews")
    assert resp.status_code == 401
    challenge = resp.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert ('resource_metadata="http://localhost:8002/.well-known/oauth-protected-resource/mcp"'
            in challenge)
    meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["authorization_servers"] == [ISSUER]
    assert meta["scopes_supported"] == ["invoices:read"]


@pytest.mark.parametrize("bad", [
    pytest.param(lambda: token(key=OTHER_KEY), id="bad-signature"),
    pytest.param(lambda: token(iss="https://evil.test/"), id="wrong-issuer"),
    pytest.param(lambda: token(aud="https://other.test/mcp"), id="wrong-audience"),
    pytest.param(lambda: token(exp=int(time.time()) - 120), id="expired"),
    pytest.param(lambda: token(exp=None), id="no-exp"),
    pytest.param(lambda: token(nbf=int(time.time()) + 600), id="not-yet-valid"),
    pytest.param(lambda: jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "scope": "invoices:read",
                                     "exp": int(time.time()) + 300}, "shared-secret-0123456789"
                                    "abcdefghijklmnop", algorithm="HS256",
                                    headers={"kid": "k1"}), id="hs256"),
    pytest.param(lambda: "not-a-jwt", id="garbage"),
])
def test_invalid_token_is_401(client, bad):
    resp = call(client, "list_pending_reviews", bearer=bad())
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"].startswith("Bearer ")


def test_missing_scope_is_403(client):
    resp = call(client, "list_pending_reviews", bearer=token(scope="openid profile"))
    assert resp.status_code == 403
    assert 'error="insufficient_scope"' in resp.headers["www-authenticate"]


def test_scp_list_claim_is_accepted(client, invoices):
    assert data(call(client, "list_pending_reviews", bearer=token(scope=None,
                                                                   scp=["invoices:read"])))


def test_missing_config_refuses_to_start(monkeypatch):
    monkeypatch.delenv("MCP_AUDIENCE", raising=False)
    with pytest.raises(RuntimeError, match="MCP_AUDIENCE"):
        mcp_server.build_app()


# ---------------------------------------------------------------- tools

def test_list_pending_reviews(client, invoices):
    rows = data(call(client, "list_pending_reviews", bearer=token()))["result"]
    assert [r["invoice_id"] for r in rows] == ["INV-001"]
    assert rows[0]["grand_total"] == "612345.10"


def test_search_invoices(client, invoices):
    t = token()
    by_name = data(call(client, "search_invoices", bearer=t, query="deccan"))["result"]
    assert [r["id"] for r in by_name] == ["INV-001"]
    assert set(by_name[0]) == {"id", "status", "decision", "vendor_name", "vendor_gstin",
                               "invoice_no", "grand_total", "created_at"}
    assert [r["id"] for r in data(call(client, "search_invoices", bearer=t,
                                       query="kp-77"))["result"]] == ["INV-002"]
    assert [r["id"] for r in data(call(client, "search_invoices", bearer=t,
                                       status="approved"))["result"]] == ["INV-002"]
    assert data(call(client, "search_invoices", bearer=t, query="%"))["result"] == []
    assert len(data(call(client, "search_invoices", bearer=t, limit=10_000))["result"]) == 2


def test_get_invoice(client, invoices):
    inv = data(call(client, "get_invoice", bearer=token(), invoice_id="INV-001"))
    assert inv["status"] == "in_review" and inv["decision"] == "hold"
    assert inv["findings"][0]["clause"] == "AP-3.3"
    assert inv["agent"] == {"recommendation": "hold", "confidence": 0.9,
                            "explanation": "Rate above PO.", "cited_clauses": ["AP-3.3"]}
    assert inv["review"]["status"] == "pending"
    assert "pdf" not in inv and "secret bytes" not in json.dumps(inv)


def test_unknown_invoice_is_a_tool_error(client, invoices):
    r = result(call(client, "get_invoice", bearer=token(), invoice_id="INV-999"))
    assert r["isError"] is True
    assert "not found" in r["content"][0]["text"]
