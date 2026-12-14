"""Read-only MCP server over GSTPilot's invoices and review queue (docs/MCP.md).

An OAuth 2.0 resource server: every request needs a bearer JWT from the configured issuer,
for this audience, with scope invoices:read. It never issues tokens and never writes.

Run from the repo root:  PYTHONPATH=backend uv run python -m app.mcp_server
"""

import functools
import logging
import os
from typing import Any, Literal

import anyio.to_thread
import jwt
import uvicorn
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from starlette.applications import Starlette

from app.db import DATABASE_URL

SCOPE = "invoices:read"
ALGORITHMS = ["RS256", "ES256"]  # asymmetric only: never "none", never HS* (key confusion)
LEEWAY_S = 30
MAX_LIMIT = 100
log = logging.getLogger("gstpilot.mcp")

Status = Literal["queued", "processing", "approved", "in_review", "rejected", "failed", "paused"]


# ---------------------------------------------------------------- auth

class JWTVerifier:
    """The SDK's TokenVerifier for JWTs signed by the issuer's JWKS keys."""

    def __init__(self, jwks_url: str, issuer: str, audience: str):
        # Caches the key set for 5 minutes and refetches on an unknown kid (key rotation).
        self.jwks = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=300, timeout=5)
        self.issuer = issuer
        self.audience = audience

    async def verify_token(self, token: str) -> AccessToken | None:
        try:  # the JWKS fetch is blocking I/O: keep it off the event loop
            return await anyio.to_thread.run_sync(self._verify, token)
        except jwt.PyJWTError as e:  # any failure is a 401, never a 500
            log.info("bearer token rejected: %s", e)
            return None

    def _verify(self, token: str) -> AccessToken:
        key = self.jwks.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key, algorithms=ALGORITHMS, issuer=self.issuer,
                            audience=self.audience, leeway=LEEWAY_S,
                            options={"require": ["exp", "iss", "aud"]})
        scp = claims.get("scp", [])  # Okta/Entra style; RFC 9068 uses the "scope" string
        scopes = str(claims.get("scope", "")).split() + (scp.split() if isinstance(scp, str)
                                                         else [str(s) for s in scp])
        return AccessToken(token=token, scopes=scopes, expires_at=int(claims["exp"]),
                           client_id=str(claims.get("azp") or claims.get("client_id")
                                         or claims.get("sub") or "unknown"),
                           subject=claims.get("sub"), claims={"iss": claims["iss"]})


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set: the MCP server refuses to start without auth"
                           " config (MCP_JWKS_URL, MCP_ISSUER, MCP_AUDIENCE). See docs/MCP.md.")
    return value


# ---------------------------------------------------------------- tools (read-only SQL)

@functools.cache
def pool() -> ConnectionPool:
    return ConnectionPool(DATABASE_URL, max_size=4, open=True,
                          kwargs={"row_factory": dict_row, "autocommit": True},
                          check=ConnectionPool.check_connection)


def _cap(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def _money(x) -> str | None:
    return None if x is None else str(x)


def search_invoices(query: str = "", status: Status | None = None, limit: int = 20) -> list[dict]:
    """Find invoices by vendor name, vendor GSTIN or invoice number (case-insensitive
    substring), optionally with one status. Newest first, at most 100."""
    q = query.strip()
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with pool().connection() as conn:
        rows = conn.execute("""
            SELECT id, status, decision, vendor_name, vendor_gstin, invoice_no, grand_total,
                   created_at
            FROM invoices
            WHERE (%(q)s = '' OR vendor_name ILIKE %(p)s OR vendor_gstin ILIKE %(p)s
                   OR invoice_no ILIKE %(p)s)
              AND (%(s)s::text IS NULL OR status = %(s)s)
            ORDER BY created_at DESC, id DESC LIMIT %(n)s""",
                            {"q": q, "p": like, "s": status, "n": _cap(limit)}).fetchall()
    return [{**r, "grand_total": _money(r["grand_total"])} for r in rows]


def get_invoice(invoice_id: str) -> dict[str, Any]:
    """One invoice: extracted fields, rule findings (each citing a policy clause), the agent's
    recommendation and explanation, and the human review state. Never the PDF."""
    with pool().connection() as conn:
        inv = conn.execute("""
            SELECT id, status, decision, vendor_name, vendor_gstin, invoice_no, grand_total,
                   error, created_at, processed_at, extraction, findings, agent
            FROM invoices WHERE id = %s""", (invoice_id,)).fetchone()
        if inv is None:
            raise ToolError(f"Invoice {invoice_id!r} not found.")
        review = conn.execute("""
            SELECT reason, recommended, status, reviewer, note, created_at, decided_at
            FROM reviews WHERE invoice_id = %s""", (invoice_id,)).fetchone()
    agent = inv["agent"]
    if agent:
        agent = {"recommendation": agent.get("recommendation"),
                 "confidence": agent.get("confidence"),
                 "explanation": agent.get("explanation"),
                 "cited_clauses": agent.get("cited_clauses", [])}
    return {**inv, "grand_total": _money(inv["grand_total"]), "agent": agent, "review": review}


def list_pending_reviews(limit: int = 50) -> list[dict]:
    """The human approval queue: invoices waiting for a person's decision, oldest first."""
    with pool().connection() as conn:
        rows = conn.execute("""
            SELECT r.invoice_id, r.reason, r.recommended, r.created_at,
                   i.vendor_name, i.vendor_gstin, i.invoice_no, i.grand_total
            FROM reviews r JOIN invoices i ON i.id = r.invoice_id
            WHERE r.status = 'pending' ORDER BY r.created_at, r.invoice_id LIMIT %s""",
                            (_cap(limit),)).fetchall()
    return [{**r, "grand_total": _money(r["grand_total"])} for r in rows]


# ---------------------------------------------------------------- app

def build_app(host: str = "127.0.0.1", port: int = 8002) -> Starlette:
    """Fails closed: missing auth config raises before anything listens."""
    jwks_url, issuer, audience = (_require_env(n) for n in
                                  ("MCP_JWKS_URL", "MCP_ISSUER", "MCP_AUDIENCE"))
    # The SDK's own resource-server hooks, not a hand-rolled middleware: its
    # RequireAuthMiddleware answers 401 (with WWW-Authenticate and the RFC 9728
    # resource_metadata URL) or 403 insufficient_scope, and it serves that metadata.
    server = MCPServer(
        "gstpilot", instructions="Read-only access to GSTPilot invoices and the review queue.",
        token_verifier=JWTVerifier(jwks_url, issuer, audience),
        auth=AuthSettings(
            issuer_url=issuer, required_scopes=[SCOPE],
            resource_server_url=os.environ.get("MCP_SERVER_URL", f"http://localhost:{port}/mcp"),
            validate_token_resource=False))  # JWTVerifier checks `aud` itself
    for fn in (search_invoices, get_invoice, list_pending_reviews):
        server.add_tool(fn, annotations=ToolAnnotations(read_only_hint=True))
    # Stateless + JSON: each call is one self-contained POST, so there is no session to
    # hijack or pin to a replica, and every request is authenticated on its own.
    return server.streamable_http_app(stateless_http=True, json_response=True, host=host)


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", 8002))
    uvicorn.run(build_app(host, port), host=host, port=port)


if __name__ == "__main__":
    main()
