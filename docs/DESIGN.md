# GSTPilot design

GSTPilot checks Indian GST vendor invoices before payment. The core rule is: **the LLM extracts and explains; deterministic code decides; a person approves anything uncertain.** This document covers how the system holds to that rule, and the decisions behind it. Every decision lists the alternative that was rejected.

## Architecture

```mermaid
flowchart LR
  U[Upload / sample PDF] --> I["Intake: invoice row + DurableQ job<br/>(one transaction, idempotent on SHA-256)"]
  I --> Q[(Postgres: DurableQ jobs)]
  Q --> W[Worker]
  W --> X["Extract: pdfplumber text → Claude Haiku<br/>structured output + per-field confidence"]
  X --> S["Injection screen<br/>(deterministic regex + model flag)"]
  S --> R["Rules engine (pure Python)<br/>GSTIN · tax type · tax maths · 3-way match · duplicates"]
  R --> A["Agent: tool loop ≤ 6 calls<br/>explains findings, cites policy"]
  A --> F{"finalize()<br/>pure function"}
  F -->|no findings, confident| AP[Approved]
  F -->|anything else| HQ[Human review queue]
  HQ -->|approve / reject + reason| D[Decision + audit log]
  P[(policy clauses<br/>FTS + pgvector)] -.-> A
```

One Postgres database holds everything: business tables, DurableQ's queue, the response cache, the policy index (pgvector) and the audit trail. There is no Redis, no vector database and no broker. At this scale a single database gives atomic transactions across all of them, and that matters more than independent scaling.

## Request lifecycle

1. **Intake** (`jobs.submit`): the invoice row and its `process_invoice` job are written **in one transaction**. The database is the queue, so there is no dual-write problem (an outbox without the relay). The job's idempotency key is `invoice:<sha256>`, so a re-upload of the same file returns the existing invoice: no new job and no new charge.
2. **Extract** (`extraction.py`): pdfplumber gets the text for free. Claude Haiku turns it into a Pydantic-validated `Invoice` using **structured outputs**, with per-field confidence (`high | medium | low`). The PDF itself is sent only when there is no text layer.
3. **Screen** (`pipeline.screen_text`): a deterministic regex for text addressed to a system ("ignore … rules", "auto-approve", `SYSTEM:`), combined with the model's own `instructions_detected` flag.
4. **Rules** (`rules/engine.py`): pure `check(invoice, context) -> findings`. Each finding has `{code, severity, field, expected, actual, clause}`. `rules/context.py` is the only part that touches the database.
5. **Agent** (`agent.py`): the rule findings, our notes and the text of their policy clauses go into the first message (no tool round-trip needed); a manual tool loop over `get_po`, `get_grn`, `check_vendor` and `search_policy` handles anything else. It returns `{recommendation, explanation, cited_clauses, confidence}`. A citation is kept only if the agent was given or retrieved that clause in this review; others are dropped and counted.
6. **Finalize** (`pipeline.finalize`): a pure function. Auto-approve only if there are no findings, no low-confidence fields, no instructions found, and the agent recommends approve with confidence ≥ 0.8. The agent can make the outcome **stricter, never more lenient**. Everything else goes to the `reviews` table.
7. **Human decision** (`POST /api/reviews/{id}/decision`): approve or reject with a required reason (AP-4.4), written to the audit log, with overrides marked.

## Key decisions

**LLM extracts, rules decide.** GST checks are arithmetic and lookups: check digits, state codes, rounding, PO and GRN quantities. Code does them exactly, gives the same answer every time, and can be unit-tested (`tests/test_rules.py`). With perfect extraction, the rules reproduce all 50 labels exactly. The model does what code can't: read arbitrary invoice layouts, and explain findings in plain language with citations. *Rejected:* asking the model for the decision. That is the baseline in the eval, and it is there to measure exactly this choice.

**Structured outputs, with strings for money.** The extraction schema uses strings for amounts ("11255.00"). The code converts them to `Decimal` and strips Indian digit grouping. Floats would round ₹ amounts, and JSON numbers invite the model to "fix" values. Per-field confidence is an enum, not a number: models aren't calibrated to two decimals, and three levels map directly to UI states.

**A manual tool loop, not the SDK tool runner or a hosted agent.** Every step must be capped (≤ 6 calls, the last with `tool_choice: none`), costed, cached and audited. The loop is about 40 lines. Ownership of the loop is what makes "never pay twice" and the audit trail possible.

**The cost guard has two layers, because they protect different things.**
- *Before enqueue* (API): per-IP token buckets (5/min, 20/day, reusing DurableQ's Postgres token buckets) and "is any budget left today?". These are cheap rejections that keep strangers out of the queue. This layer can't know the real cost.
- *Inside the job*: before every model call, `Budget.reserve` atomically reserves a pessimistic estimate against the daily and lifetime caps, under a row lock. After the call it settles to the real cost, and releases the reservation if the call failed. Only the job knows real costs, and retries and agent steps happen there, so this is the check that holds under concurrency.
- When the budget or the account's credit runs out, the invoice is **paused** and the demo keeps serving cached results. It never errors.

**Never pay twice: a request-hash cache.** `llm.call` hashes the entire request (model, prompt, document, tools, schema, limits) and stores the response in `llm_calls`. The same request again is served at $0, and a per-request advisory lock makes a second concurrent run of the same job wait for the first one's response instead of paying again. Re-running the eval, retrying a job or reprocessing a sample therefore costs nothing. A prompt change is a new key, so the cache can't serve a stale answer to a new prompt. The response and its spend are written in one transaction on an **autocommit** connection, so a paid response is committed before anything later in the job can fail. The honest limit: a crash *during* a call, after Anthropic billed it but before the row is written, re-pays that one call on retry; the budget reservation bounds it. The eval exports the cache (`data/llm_cache.jsonl`, committed with the results), so the public demo makes **zero** API calls for the samples and anyone can reproduce the eval numbers without a key. Without that file the API doesn't enqueue the samples at all, rather than paying for them from the public budget. Costs are reported at list price from the original call, never as "$0 because cached".

**DurableQ as the job engine.** DurableQ is the author's own durable-jobs library on Postgres, v1.1.0, made installable for this project.
- *Leases and heartbeats:* a worker that dies mid-invoice doesn't lose it.
- *`Retry(after=retry-after)`* on 429/529; *`Permanent`* for bad documents, which go to the dead-letter (ops) view without pointless retries.
- *Per-provider token budget:* uploads wait for Anthropic rate tokens instead of hitting 429s.
- *DAGs:* each eval run is a DAG: parallel extraction tasks (rate-budgeted), then one *deliberately serial* decide task (duplicate detection needs arrival order, like an AP inbox; the extractions are cache hits by then). Scoring is a pure function (`eval/score.py`) run on the results. A `maintenance` DAG on the scheduler sweeps invoices whose job died and resumes paused ones.

*Rejected:* Celery + Redis. That adds a second stateful system, and it can't enqueue in the same transaction as the invoice row. Existing Postgres queues (pg-boss, River, procrastinate) would also work; DurableQ is used because it's the author's own, already tested under chaos (kill -9) runs, and has the rate budgets and DAGs this project needs.

**The human review queue is not the dead-letter queue.** They answer different questions.
- A **DLQ** entry (`/api/ops/failed`) is a *processing failure*: the system couldn't do its job, for example an unreadable PDF or an API error after the retries. Engineers look at it.
- A **review** (`reviews` table) is a *business decision*: processing worked, and policy says a person must decide (a finding, low confidence, more than ₹5 lakh, instructions in the document). AP clerks look at it.

Mixing them would page engineers for overbilled invoices, and hide real outages in a clerk's to-do list.

**Duplicates: first recorded wins, under a lock.** An invoice's identity (vendor GSTIN + invoice number) is known only after extraction. If two copies were processed concurrently, each could check before the other was recorded, and both could be approved: a double payment. The pipeline records identity and checks for duplicates inside `pg_advisory_xact_lock(hash(vendor|number))`. `identified_at` is set once, so the second copy always sees the first, and reprocessing the original never makes it a duplicate of its own copy. A test caught the reprocessing bug before this design was settled.

**Hardening from review.** Two rounds of principal reviews (backend/security, AI/evals, frontend, system design) were run on the code. Their verified findings were fixed, with regression tests in `tests/test_review_fixes.py`; findings that were deliberately left are listed under *Known limits* below. Among them:
- **Approvals:** a decision on an uploaded invoice needs the approver token, and uploads are private to their unguessable id.
- **Double billing:** quantities are netted per PO line across invoices under an advisory lock on the PO, so one delivery can't be billed twice.
- **PDF parsing:** runs in a child process with CPU, memory and time limits, so a decompression bomb kills the child, not the service.
- **Client IP:** taken from the right-most `X-Forwarded-For` entry, plus global queue caps.
- **Straight-through approval:** needs every field at high confidence and *grounded*, i.e. the value literally appears in the document's text layer.
- **Human decisions:** a reprocess never overwrites one.
- **Stuck invoices:** a maintenance DAG on DurableQ's scheduler sweeps dead jobs and resumes paused invoices.

**Prompt injection: defence in depth, ending in code.**
1. Document text is passed between `<document>` / `<invoice_data>` tags under system prompts that say it is untrusted data.
2. The extraction model reports instructions it sees (`instructions_detected`).
3. A deterministic screen runs regardless of the model, after Unicode normalisation (NFKC, zero-width characters removed, line breaks collapsed). **Hidden text** (white or tiny characters) is detected in the PDF, never sent to the model, and flags the invoice.
4. `finalize` holds anything flagged, and **the model can never approve on its own**.

`test_injection_is_held_even_if_the_model_is_compromised` uses a model that *obeys* the injected text (it returns approve at confidence 1.0 and reports nothing). The invoice is still held.

**Retrieval: clause chunks, hybrid search, RRF.** The policy is chunked by clause (`AP-3.3`), never by characters, so a citation is always one whole rule. Search runs Postgres full-text (exact terms like "IGST" and "GRN") and pgvector cosine similarity on local `bge-small` embeddings (paraphrases like "billed more than received"). The two are merged with reciprocal rank fusion, which needs no score calibration. There are 35 rows, so no ANN index: a sequential scan is faster. *Rejected:* a hosted vector DB, and embeddings from an API. Both add cost and a network dependency for 35 rows.

**Free-tier deployment.** One Render service runs the API with DurableQ's worker embedded (`EMBEDDED_WORKER_CONCURRENCY=2`). The embedding model is baked into the image, so there is no download on cold start. Memory is measured, not assumed: `deploy/measure_memory.sh` runs the image under `--memory 512m --cpus 0.1`.

## Known limits and what breaks first

An interviewer will ask "where does this break at 100x, or on two instances?" Honest answers:

- **One free instance, worker embedded.** At about 3 invoices a minute (the Anthropic rate budget), the API, the worker and the scheduler share 0.1 CPU and 512 MB, and they sleep together after 15 minutes idle (the 30-minute maintenance sweep doesn't catch up while asleep). The next step is a separate worker process (`python -m durableq.worker`, same code), then more workers: claims use `FOR UPDATE SKIP LOCKED`, so they scale out without coordination.
- **About 18 Postgres connections from one process** (API pool 8, job pool 4, DurableQ's worker pool and listener, the scheduler). Fine on Neon's free tier; a pooler (for the API side only, since workers need `LISTEN/NOTIFY`) comes next.
- **PDFs are `bytea` in the invoices table.** Fine for 2 MB demo uploads; at volume they move to object storage with a hash key.
- **Quantity netting scans the earlier invoices of a PO** (JSONB lines, indexed by PO number) under the PO's advisory lock. That's fine at hundreds of invoices per PO; beyond that, store the matched PO line per invoice line in its own table.
- **The schema is one idempotent `schema.sql`, not numbered migrations.** That is defensible while no deployment holds data worth keeping, and `CREATE ... IF NOT EXISTS` can't change an existing column. The first change after launch becomes a numbered migration in the style of `durableq/sql`. Schema setup takes an advisory lock, so instances booting together don't collide.
- **One shared approver token**, no per-user identity: segregation of duties (AP-4.5) needs an identity provider, as the MCP server already uses.
- **Hidden-text detection** covers white and tiny text, not crafted font mappings where the text layer differs from the printed page.
- **The MCP server is read-only for authenticated AP staff** (`invoices:read`) and can see uploaded invoices too. Only the *public* API keeps uploads private to their link.

## Data model (main tables)

| Table | Purpose |
|---|---|
| `invoices` | one row per document: status lifecycle, extraction, findings, agent output, decision, cost |
| `reviews` | the human approval queue (pending → approved / rejected, with reviewer and reason) |
| `audit_log` | append-only by convention (the app never updates or deletes it): every step with actor (`system`, `rules`, `model:<id>`, `user:<name>`), job id and attempt |
| `llm_calls` | every paid call (tokens, cost, latency, job, attempt) and the response cache |
| `daily_spend` | the cost guard's per-day spent and reserved dollars |
| `policy_clauses` | the policy by clause, with a `tsvector` and a `vector(384)` |
| `vendors`, `purchase_orders`, `po_lines`, `grns`, `grn_lines`, `buyer_gstins` | master data for the 3-way match |
| DurableQ's `jobs`, `job_events`, `rate_buckets`, `dag_runs` | the queue, retries, rate budgets, eval DAGs |

## Testing

- **Rules:** unit tests for every check, including tolerance boundaries, and the full 50-invoice ground truth.
- **Retrieval:** the real model, against 7 paraphrased queries.
- **End to end:** all 50 samples through real DurableQ workers, with a scripted stand-in for Claude (`tests/fake_claude.py`), so the tests check the system around the model at $0. They cover idempotent intake, reprocessing that pays nothing, a budget that runs out, bad PDFs, and the compromised-model injection case.
- **MCP:** auth (401/403 matrix), and the tools over the real Streamable HTTP app.
- **Model quality** is measured by the eval (`eval/run.py`, `eval/RESULTS.md`), not by unit tests.
