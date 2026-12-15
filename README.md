# GSTPilot

**An AI agent for Indian GST invoice reconciliation, built so the model never has the last word.** Accounts-payable teams check every vendor invoice against GST rules, the purchase order and the goods receipt by hand. GSTPilot does the reading and the checking:
- **Claude extracts** the invoice into schema-validated JSON with per-field confidence.
- **Deterministic code decides:** GSTIN check digits, CGST/SGST vs IGST, tax arithmetic, a 3-way PO–GRN–invoice match, and duplicates.
- **An agent explains** every finding with cited policy clauses.
- **Anything uncertain goes to a human approver.**

A published eval compares it against a single-prompt baseline.

**Live demo:** [gstpilot-phi.vercel.app](https://gstpilot-phi.vercel.app) (API: [gstpilot-api.onrender.com/docs](https://gstpilot-api.onrender.com/docs); free tier, first load can take ~1 min) · **Eval:** [`eval/RESULTS.md`](eval/RESULTS.md) · [`ERROR_ANALYSIS.md`](eval/ERROR_ANALYSIS.md) · **Design:** [`docs/DESIGN.md`](docs/DESIGN.md) · **Customer brief:** [`docs/CUSTOMER_BRIEF.md`](docs/CUSTOMER_BRIEF.md)

![GSTPilot demo: review queue, an invoice with injected instructions held for a person, the agent's cited explanation, and the eval page](docs/demo.gif)

Built on **[DurableQ](https://github.com/Raj-9033/durableq)**, my Postgres job engine: every invoice is a durable job (idempotent on the PDF's hash), Claude calls are paced by its rate budget, and the eval runs as DurableQ DAGs.

## Eval results

50 labelled synthetic GST invoices with 15 planted discrepancies (7 types) and 5 prompt-injection invoices. All numbers come from `eval/run.py` at commit `183d962`; re-running it is free, because every response is cached.

| System (Claude Haiku 5.5, N=50) | Finding precision | Recall | Decisions right | False approvals | Clean invoices auto-approved | Injections held | Cost / invoice | p95 model time |
|---|---|---|---|---|---|---|---|---|
| **agent + deterministic rules** | **100%** | 100% | 100% | **0** | 27/27 | **5/5** | **$0.0011** | 10.6 s |
| single-prompt baseline (same facts) | 77.3% | 100% | 100% | 0 | 27/27 | 5/5 | $0.0012 | 9.0 s |
| reference: always hold | – | 0% | 38% | 0 | 0/27 | – | – | – |

- **Both reach the right decision; only one gives the right reasons.** The baseline reported 5 findings that aren't true, such as blaming the GST rate when the tax *amount* was wrong. In accounts payable the reason is what the vendor and the auditor act on. The rules engine reports one finding per root cause, computed the same way every time. See [ERROR_ANALYSIS.md](eval/ERROR_ANALYSIS.md).
- **Model choice:** on the same 20-invoice subset, **Sonnet 5.5 scored identically at about 16× the cost** ($0.0168 per invoice vs $0.0011), so Haiku is the right model here.
- **Extraction:** 100% of 1,174 fields correct. **Injection defence:** the deterministic screen caught 5/5 with 0 false alarms on the 45 ordinary invoices; the model alone flagged 4/5.
- **Honest caveat:** these are clean digital PDFs in 4 layouts, so extraction is at its ceiling here. Scanned invoices would be the next, harder benchmark. The total API spend for all of this was **$0.46**.

## Architecture

```mermaid
flowchart LR
  U[PDF upload] --> I["Intake<br/>invoice + DurableQ job, one transaction"]
  I --> X["Claude extracts<br/>structured output + confidence"]
  X --> S["Screens<br/>grounding · hidden text · injection"]
  S --> R["Rules decide<br/>GSTIN · tax · 3-way match · duplicates"]
  R --> A["Agent explains<br/>tools + cited policy clauses"]
  A --> F{"finalize()"}
  F -->|clean and certain| OK[Auto-approved]
  F -->|anything else| H[Human approval queue]
```

- **The LLM extracts and explains; code decides.** `finalize()` is a pure function: the agent can make an outcome stricter, never approve on its own. A test runs a *prompt-injected* model that answers "approve, confidence 1.0", and the invoice is still held.
- **Jobs on [DurableQ](https://github.com/Raj-9033/durableq)** (my Postgres job engine):
  - an idempotent intake (the same file is one invoice, charged once);
  - retries on 429/529 and a dead-letter view for bad documents;
  - a per-provider token budget;
  - the eval runs as DAGs.
- **A paid response is never paid for again:** every model call is cached by a hash of the request, under a per-request lock, and costs are logged per call. A crash *during* a call can re-pay that one call; the budget reservation bounds it.
- **Two-layer cost guard:** per-IP limits before enqueue, then reserve-then-settle against daily and lifetime dollar caps around every call. When money runs out, it pauses and keeps serving the demo.
- **One Postgres for everything:** the business tables, the queue, the response cache, the audit log, and pgvector + full-text policy search.

## What's inside

| Part | Where |
|---|---|
| Seeded synthetic data: 50 invoices in 4 layouts, POs, GRNs, labels, AP policy | `data/` |
| Rules engine (pure functions, policy clause on every finding) | `backend/app/rules/` |
| Extraction, agent, baseline, retrieval, cost guard, pipeline | `backend/app/` |
| FastAPI API ([contract](docs/API.md)) | `backend/app/main.py` |
| MCP server: Streamable HTTP, OAuth resource server, JWT via JWKS, scope `invoices:read` | `backend/app/mcp_server.py`, [docs](docs/MCP.md) |
| Next.js + TypeScript UI: review queue, PDF beside the extracted fields, cited clauses, approvals, evals | `frontend/` |
| Eval runner (DurableQ DAGs), results | `eval/` |

## Quick start

```bash
docker compose up -d --build       # Postgres + pgvector on :5434, API with embedded worker on :8001
cd frontend && npm install && npm run dev   # UI on :3000
```

Without an API key, the 50 samples are served from cached model results (once the eval has produced them) and live upload is off. To run live: put `ANTHROPIC_API_KEY=...` in `.env`. The daily cap defaults to $0.05.

```bash
uv sync && uv run pytest          # real Postgres, a scripted model, $0
uv run --env-file .env python eval/run.py --dry-run    # what would run and what is cached
```

## Security

- **Prompt injection:**
  - document text is delimited data under system prompts that say so;
  - the model reports instructions it sees, and a deterministic screen also checks for them (after Unicode normalisation);
  - hidden (white or tiny) text is stripped and flags the invoice;
  - extracted values must appear in the document (grounding);
  - code makes the decision.
- **Approvals:** the demo's sample invoices can be decided by anyone. Uploaded invoices need the approver token and are private to their unguessable id on the public API (the authenticated MCP server, for AP staff, can see them).
- **Untrusted PDFs:** parsed one at a time in a child process with CPU, memory and time limits, and only after the rate limits admit the upload (a decompression bomb can't take the service down); request bodies over 2 MB are refused before they're read.
- **Abuse:**
  - per-IP limits, taken from the right-most `X-Forwarded-For` entry;
  - global caps on queued and daily uploads;
  - dollar caps per day and lifetime.
- **MCP:** a read-only resource server; asymmetric JWTs only, issuer, audience and scope checked. It fails closed without config.

## Known limitations

- **Synthetic data:** digital PDFs in 4 layouts, so real-world (scanned, messy) accuracy will be lower. The generator and the rules share the GST arithmetic, so recall on planted discrepancies mainly measures extraction.
- **Hidden-text detection** covers white and tiny text. A crafted font mapping, where the text layer differs from the printed page, isn't detected.
- **Approvals use one shared approver token,** not per-user identity. AP-4.5 (segregation of duties) needs an identity provider.
- **Free tier:** the API sleeps after about 15 minutes idle, so the first request takes about a minute. The UI shows "waking the server".

## How I built this

I designed the system, made the calls documented in [DESIGN.md](docs/DESIGN.md), and reviewed every change. For implementation I used **Claude Code as an AI pair programmer**. Quality came from the process, not from trusting generated code:

- **Tests against real Postgres** (unit, retrieval, end-to-end through real DurableQ workers with a scripted model, concurrency, MCP auth), with CI on every push.
- **Two rounds of independent reviews** (backend/security, AI/evals, frontend, system design). Every verified finding was fixed with a regression test, for example a double-payment race, a PDF decompression bomb, and an eval that would have favoured my own system. Rejected findings are explained in the commits.
- **A paid smoke test before the full eval**, and a **live end-to-end test** of the deployed demo, which caught a finding that the model misread as a data error ([ERROR_ANALYSIS.md](eval/ERROR_ANALYSIS.md)).

## Docs

[Design decisions](docs/DESIGN.md) · [API](docs/API.md) · [MCP](docs/MCP.md) · [Deploy for $0](docs/DEPLOY.md) · [Customer brief](docs/CUSTOMER_BRIEF.md)

MIT licensed. All companies, people and GSTINs in the data are invented.
