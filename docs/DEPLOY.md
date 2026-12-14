# Deploying GSTPilot for $0

| Part | Host | Plan |
|---|---|---|
| Postgres 16 + pgvector | Neon | Free |
| API + DurableQ worker (embedded) | Render web service (Docker) | Free: 512 MB, 0.1 CPU, sleeps after ~15 min idle |
| Next.js frontend | Vercel | Hobby |

Secrets live only in the hosts' environment settings. `.env` is gitignored; `.env.example` shows the names.

## 1. Database (Neon)

1. Create a project `gstpilot` (region close to Render's, e.g. AWS Singapore).
2. In the SQL editor run `CREATE EXTENSION IF NOT EXISTS vector;` (the API also does this at startup when it has the privilege).
3. Copy the **direct** connection string (not the pooled `-pooler` host): DurableQ's workers use `LISTEN/NOTIFY`, which a transaction pooler breaks. Keep `sslmode=require`.

There's nothing to migrate by hand. At startup the API applies DurableQ's migrations and GSTPilot's schema, seeds the master data, indexes the policy, loads `data/llm_cache.jsonl` and, only if that file exists, enqueues the 50 samples (served from the cache, $0). **Run the eval and commit its results before the first deploy.**

## 2. API (Render)

1. Give Render's GitHub app access to the `gstpilot` repository (Account settings → GitHub → *Only select repositories*).
2. New → Blueprint → select the repo. `render.yaml` defines one free web service.
3. Set the secret env vars when asked:
   - `DATABASE_URL`: the Neon direct URL
   - `CORS_ORIGINS`: the Vercel URL, e.g. `https://gstpilot.vercel.app`
   - `ANTHROPIC_API_KEY`: optional. Without it, live upload is off and the demo serves the cached samples.
   - `DAILY_CAP_USD` (default `0.05`) and `TOTAL_CAP_USD` (default `1.00`) bound what strangers can spend.
4. Verify:
   - `https://<service>.onrender.com/healthz` returns `{"status":"ok"}`
   - `/api/invoices` lists 50 invoices that reach `approved` / `in_review` within a minute or two
   - `/docs` shows the OpenAPI page

The first request after idle takes about a minute (cold start); the UI shows "Waking the server…".

Memory: run `sh deploy/measure_memory.sh` locally before deploying. It runs the image under the free tier's limits and prints peak memory (last measured: about 306 MiB of 512 MiB, healthy after 26 s, before the live eval; re-measure after it).

Client IPs: the per-IP limits trust the right-most `X-Forwarded-For` entry (`TRUST_PROXY=1`). After the first deploy, send one request with a made-up `X-Forwarded-For` and check the logged address is yours, not the made-up one; adjust if Render adds another hop.

## 3. Frontend (Vercel)

1. Give Vercel's GitHub app access to the repo. New Project → import `gstpilot` → **Root Directory `frontend`**.
2. Environment variable `NEXT_PUBLIC_API_URL=https://<service>.onrender.com`. The build fails without it, so the site can never silently call localhost.
3. Settings → turn off "Improve models with my data" if offered.
4. Put the Vercel URL into Render's `CORS_ORIGINS` and redeploy the API.

## 4. MCP server (optional)

The MCP server (`python -m app.mcp_server`) needs an OAuth issuer (JWKS URL, issuer, audience); see `docs/MCP.md`. It isn't part of the free deployment: the public demo has no identity provider. Run it locally against the same database.

## Updating the demo results

`uv run python eval/run.py` writes `eval/results.json`, `eval/RESULTS.md` and `data/llm_cache.jsonl`. Commit them from a clean tree and redeploy: the demo serves the new cached results.
