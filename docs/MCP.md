# GSTPilot MCP server

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server that lets an AI assistant (Claude Desktop, Claude Code, any MCP client) look up invoices and the human review queue. Code: `backend/app/mcp_server.py`. Tests: `tests/test_mcp.py`.

It is built on the official MCP Python SDK (`mcp` 2.x, `MCPServer`), served over **Streamable HTTP** at `/mcp`, in stateless JSON mode: every call is one self-contained, separately authenticated POST.

## Tools

All three are annotated `readOnlyHint: true` and only run `SELECT`s with bound parameters. Money is a decimal string, timestamps are ISO 8601 UTC, as in [API.md](API.md).

| Tool | Arguments | Returns |
|---|---|---|
| `search_invoices` | `query: str = ""`, `status: str \| None`, `limit: int = 20` | Newest first: `id, status, decision, vendor_name, vendor_gstin, invoice_no, grand_total, created_at`. `query` is a case-insensitive substring of vendor name, GSTIN or invoice number (`%` and `_` are literal). `status` is one of `queued, processing, approved, in_review, rejected, failed, paused`. |
| `get_invoice` | `invoice_id: str` | `id, status, decision, vendor_*, invoice_no, grand_total, error, created_at, processed_at`, `extraction` (fields + per-field confidence), `findings` (each with its policy `clause`), `agent` (`recommendation, confidence, explanation, cited_clauses` as clause ids) and `review` (or `null`). An unknown id is a tool error (`isError: true`, "Invoice 'X' not found."), not a protocol error. |
| `list_pending_reviews` | `limit: int = 50` | The approval queue, oldest first: `invoice_id, reason, recommended, created_at, vendor_name, vendor_gstin, invoice_no, grand_total`. |

`limit` is clamped to 1–100. The PDF is never returned: the queries do not select it.

## Security model

- **Resource server only.** The server never issues tokens and has no login page. Tokens come from your OIDC / OAuth 2.0 provider (Auth0, Okta, Keycloak, Entra ID, ...). The server only needs the provider's JWKS URL, issuer and the audience you registered for this API.
- **Every request** to `/mcp` needs `Authorization: Bearer <JWT>`. The token must:
  - be signed with **RS256 or ES256** by a key in the JWKS (`none` and HS* are refused, so an attacker can't sign with the public key as an HMAC secret). Keys are cached for 5 minutes and refetched when an unknown `kid` appears (key rotation).
  - have `iss` equal to `MCP_ISSUER` and `aud` equal to (or containing) `MCP_AUDIENCE`.
  - have `exp` (required) and, if present, a valid `nbf`. Leeway is 30 s for `nbf`/`iat`. The SDK also refuses an expired `exp` with no leeway.
  - carry scope **`invoices:read`**, in the space-separated `scope` claim (RFC 9068) or an `scp` list or string (Okta, Entra).
- **Responses.** No token or an invalid one → `401` with `WWW-Authenticate: Bearer error="invalid_token", ..., resource_metadata="<url>"`. A valid token without the scope → `403` with `error="insufficient_scope"`. The `resource_metadata` URL serves RFC 9728 Protected Resource Metadata (`/.well-known/oauth-protected-resource/mcp`) naming the issuer and scope, so an OAuth-capable MCP client can discover where to get a token.
- **Read-only.** No tool writes. Approving or rejecting a review stays in the web UI / HTTP API, where a person must give a reason (policy AP-4.4).
- **Fail closed.** If `MCP_JWKS_URL`, `MCP_ISSUER` or `MCP_AUDIENCE` is missing, the server refuses to start. There is no "auth off" switch.
- Authorization is all-or-nothing: any holder of `invoices:read` sees every invoice. There is no per-vendor or per-tenant filtering.
- Bound to `127.0.0.1` by default, where the SDK also turns on DNS-rebinding protection (Host/Origin checks). Behind a proxy, set `MCP_HOST=0.0.0.0` and terminate TLS at the proxy. Bearer tokens must only travel over HTTPS.

## Configuration (environment variables)

| Variable | Required | Meaning |
|---|---|---|
| `MCP_JWKS_URL` | yes | The provider's JWKS, e.g. `https://<tenant>.auth0.com/.well-known/jwks.json`, or Keycloak's `https://<host>/realms/<realm>/protocol/openid-connect/certs` |
| `MCP_ISSUER` | yes | Exact `iss` value, e.g. `https://<tenant>.auth0.com/` (note Auth0's trailing slash) |
| `MCP_AUDIENCE` | yes | Exact `aud` value: the API identifier you created for GSTPilot in the provider |
| `MCP_SERVER_URL` | no | Public URL of this endpoint, advertised in the 401 and the metadata. Default `http://localhost:<MCP_PORT>/mcp` |
| `MCP_HOST` | no | Bind address, default `127.0.0.1` |
| `MCP_PORT` | no | Default `8002` |
| `DATABASE_URL` | no | Same database as the API (default `postgresql://gstpilot:gstpilot@localhost:5434/gstpilot`) |

## Run

From the repo root, with Postgres up (`docker compose up -d db` or however you run the API):

```bash
export MCP_JWKS_URL=https://<tenant>.auth0.com/.well-known/jwks.json
export MCP_ISSUER=https://<tenant>.auth0.com/
export MCP_AUDIENCE=https://gstpilot.example.com/mcp
PYTHONPATH=backend uv run python -m app.mcp_server     # http://127.0.0.1:8002/mcp
```

The server reads the database the API fills; it doesn't create the schema. Start the API once first.

## Try it without an identity provider

A throwaway key, a JWKS served from a local folder, and a one-hour token. Run it from the repo root (it uses the project's `pyjwt` and `cryptography`):

```bash
mkdir -p /tmp/gstpilot-idp && uv run python - <<'EOF'
import json, time, jwt
from cryptography.hazmat.primitives.asymmetric import rsa
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
json.dump({"keys": [{**jwk, "kid": "dev", "alg": "RS256", "use": "sig"}]},
          open("/tmp/gstpilot-idp/jwks.json", "w"))
now = int(time.time())
print(jwt.encode({"iss": "http://localhost:9000/", "aud": "gstpilot-mcp", "sub": "dev",
                  "scope": "invoices:read", "iat": now, "exp": now + 3600},
                 key, algorithm="RS256", headers={"kid": "dev"}))
EOF
```

It prints the token: `export TOKEN=<that token>`. Then, in two terminals:

```bash
python3 -m http.server 9000 --directory /tmp/gstpilot-idp        # the "IdP": serves jwks.json

MCP_JWKS_URL=http://localhost:9000/jwks.json MCP_ISSUER=http://localhost:9000/ \
MCP_AUDIENCE=gstpilot-mcp PYTHONPATH=backend uv run python -m app.mcp_server
```

And call a tool:

```bash
curl -s http://localhost:8002/mcp -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_pending_reviews","arguments":{}}}'
```

The private key exists only in that one Python process, so re-run the snippet (it rewrites `jwks.json`) for a new token. Never point a real deployment at a JWKS you can write to.

## Connect Claude Desktop

Claude Desktop's `claude_desktop_config.json` launches local (stdio) servers, so a remote Streamable HTTP server with a fixed bearer token goes through the [`mcp-remote`](https://www.npmjs.com/package/mcp-remote) bridge (needs Node.js):

```json
{
  "mcpServers": {
    "gstpilot": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8002/mcp",
               "--header", "Authorization:${GSTPILOT_AUTH}"],
      "env": { "GSTPILOT_AUTH": "Bearer <paste the JWT here>" }
    }
  }
}
```

The header value is in `env` (no space after `Authorization:`) because some platforms split arguments with spaces. For anything but localhost use `https://`. Restart Claude Desktop after editing, then ask e.g. "What's waiting in the GSTPilot review queue?".

Tokens expire, so a pasted token works until its `exp`. For long-lived use, prefer a client that runs the OAuth flow itself: the 401 + RFC 9728 metadata above is what such clients use for discovery. Claude Code can also connect directly without a bridge: `claude mcp add --transport http gstpilot http://localhost:8002/mcp --header "Authorization: Bearer <JWT>"`.

## What is and isn't verified

- Verified by `tests/test_mcp.py` against the real Streamable HTTP app and a real Postgres: 401 for no token, bad signature, wrong issuer, wrong audience, expired, missing `exp`, `nbf` in the future, HS256, garbage; 403 for missing scope; the `scp` list form; the `resource_metadata` header and metadata document; fail-closed startup; all three tools, including the PDF never appearing and an unknown id as a tool error.
- Verified by hand: `python -m app.mcp_server` refuses to start without config; with the local-IdP recipe above it answers 401 with the metadata URL, serves the metadata, and accepts the minted token (`initialize` and `tools/call`).
- **Not verified:** the Claude Desktop + `mcp-remote` setup and the `claude mcp add` command above (written from those tools' documentation, not run here), and any specific IdP's token format (Auth0, Okta and Keycloak were not tested; check your provider puts the scope in `scope` or `scp` and sets `aud` to your API identifier). The tests use the raw JSON-RPC wire, not the SDK's client.
