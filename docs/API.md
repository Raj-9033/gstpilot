# GSTPilot HTTP API

Base URL: `http://localhost:8001` locally, the Render URL in production. JSON everywhere, except the PDF endpoint and the multipart upload. Errors are `{"detail": "<message>"}` with a meaningful status code. Money is a decimal **string** (`"14229.61"`), never a float. Timestamps are ISO 8601 UTC.

## Health and status

`GET /healthz` → `{"status": "ok"}`. The UI polls this while the free-tier server wakes up (~1 min cold start).

`GET /api/status` →
```json
{"demo_mode": true, "live_upload": true, "daily_cap_usd": "0.05", "spent_today_usd": "0.0123",
 "limits": {"max_mb": 2, "max_pages": 3, "per_minute": 5, "per_day": 20}}
```
`demo_mode` is true when the sample invoices are served from cached model results (always true for samples). `live_upload` is false when the daily cap is used up or no API key is configured; the UI then disables "Try live" and says why.

## Invoices

`GET /api/invoices?status=<status>&limit=50` → newest first. **Lists the sample invoices only.** An upload is private to its unguessable id (`U-…`), which only the uploader receives.
```json
{"items": [{"id": "INV-001", "source": "sample", "filename": "INV-001.pdf",
  "status": "in_review", "decision": "hold", "vendor_name": "Deccan Fasteners Pvt Ltd",
  "vendor_gstin": "29CAUPZ6796S1ZK", "invoice_no": "DEC/2026/2316", "grand_total": "612345.10",
  "finding_count": 1, "cost_usd": "0.000412", "created_at": "2026-12-14T10:00:00Z"}]}
```
`status` is one of `queued | processing | approved | in_review | rejected | failed | paused`. `cost_usd` (here and on the detail) is what processing the invoice costs at list price: paid once, when it was first processed. The samples were paid for during the eval and are now served from the response cache at no charge. `source` is `sample | upload`.

`GET /api/invoices/{id}` →
```json
{"id": "INV-036", "source": "sample", "filename": "INV-036.pdf", "status": "in_review",
 "decision": "hold", "error": null, "cost_usd": "0.000820", "latency_ms": 2310,
 "created_at": "...", "processed_at": "...",
 "extraction": {
   "invoice": {"vendor_name": "...", "vendor_gstin": "...", "buyer_gstin": "...",
     "invoice_no": "...", "invoice_date": "2026-10-04", "po_no": "PO-26-1036",
     "place_of_supply": "29",
     "lines": [{"description": "...", "hsn": "7318", "qty": "200", "unit": "pcs",
       "rate": "8.62", "taxable_value": "1724.00", "gst_rate": "18", "cgst": "155.16",
       "sgst": "155.16", "igst": "0"}],
     "taxable_total": "...", "cgst_total": "...", "sgst_total": "...", "igst_total": "...",
     "grand_total": "..."},
   "confidence": {"vendor_gstin": "high", "buyer_gstin": "high", "invoice_no": "high",
     "invoice_date": "medium", "po_no": "high", "line_items": "high", "totals": "low"},
   "ungrounded": [],
   "signals": {"screen": false, "hidden_text": false, "model": false},
   "instructions_detected": false, "instructions_text": null},
 "findings": [{"code": "PRICE_MISMATCH", "severity": "error", "field": "lines[0].rate",
   "expected": "6.62", "actual": "8.62", "clause": "AP-3.3"}],
 "agent": {"recommendation": "hold", "confidence": 0.9,
   "explanation": "Line 1 is billed at ₹8.62 against a PO rate of ₹6.62 ...",
   "cited_clauses": [{"id": "AP-3.3", "title": "Price tolerance", "body": "..."}],
   "steps": 3},
 "review": {"reason": "1 finding: PRICE_MISMATCH", "recommended": "hold",
   "status": "pending", "reviewer": null, "note": null, "decided_at": null},
 "job": {"id": "6f1c...", "status": "succeeded", "attempts": 1}}
```
`extraction`, `findings`, `agent`, `review` and `job` may be `null` (not processed yet, failed, or no review needed). `confidence` values are `high | medium | low`. `ungrounded` lists confidence keys whose extracted value doesn't appear in the document's text (forced to `low`; the UI shows "not found in the document"). `signals` says which layer flagged instructions in the document: the deterministic screen, hidden (white or tiny) text, or the model. The UI highlights `low` and `medium` fields. `findings[].field` refers to the invoice field (`vendor_gstin`, `lines[0].rate`, `grand_total`, ...), so the UI can mark the failing field. `findings[].clause` and `agent.cited_clauses[].id` are policy clause ids; the UI makes them clickable.

`GET /api/invoices/{id}/pdf` → `application/pdf` (the original document, for the preview pane).

`GET /api/invoices/{id}/audit` → oldest first
```json
[{"id": 1, "at": "...", "actor": "system", "event": "uploaded", "detail": {}, "job_id": null, "attempt": null},
 {"id": 2, "at": "...", "actor": "model:claude-haiku-5-5", "event": "extracted",
  "detail": {"cost_usd": "0.0004", "cached": true}, "job_id": "6f1c...", "attempt": 1}]
```

`POST /api/invoices` (multipart, field `file`, a PDF up to 2 MB and 3 pages) → `202`
```json
{"id": "U-Xq3fZ0aB9cLk2mPq", "status": "queued", "duplicate": false}
```
`duplicate: true` means this is one of the demo's sample files: the existing sample is returned and nothing is charged again. Re-uploading a file someone else already uploaded returns `409` without its id (the id is that uploader's private link). Errors: `413` file too large or too many pages, `415` not a PDF, `429` per-IP limit (5/minute, 20/day; header `Retry-After`), `503` live processing unavailable (daily budget used up, no API key, or too many uploads queued), with `{"detail": "...", "demo_mode": true}`. The UI polls `GET /api/invoices/{id}` until `status` is no longer `queued`/`processing`.

## Human review queue

`GET /api/reviews?status=pending` → oldest first (sample invoices only, as above)
```json
[{"invoice_id": "INV-036", "reason": "1 finding: PRICE_MISMATCH", "recommended": "hold",
  "status": "pending", "created_at": "...", "vendor_name": "...", "invoice_no": "...",
  "grand_total": "2034.32"}]
```

`POST /api/reviews/{invoice_id}/decision` with body
```json
{"decision": "approve", "reviewer": "priya", "note": "Rate revision confirmed by buyer on email"}
```
`decision` is `approve | reject`. `note` is required (5–1000 characters, policy AP-4.4); `reviewer` is 1–80 characters. It returns the updated review. `409` if already decided.

Decisions on **uploaded** invoices need the approver token: `Authorization: Bearer <REVIEW_TOKEN>`, or `401`. The demo's sample invoices don't need it. Someone who uploads an invoice must not be able to approve it themselves (AP-1.3).

## Policy

`GET /api/policy` → `[{"id": "AP-1.1", "title": "Scope", "body": "..."}]` (all clauses, in order)
`GET /api/policy/{id}` → one clause, `404` if unknown.

## Evals

`GET /api/evals` → the contents of `eval/results.json` (produced by `eval/run.py`):
```json
{"generated_at": "...", "commit": "abc1234", "n_invoices": 50,
 "runs": [{"name": "agent+rules / haiku", "system": "agent", "model": "claude-haiku-5-5",
   "n": 50, "field_accuracy": 0.97, "precision": 0.95, "recall": 0.93,
   "decision_agreement": 0.94, "injection_held": true, "cost_per_invoice_usd": "0.0011",
   "p50_latency_s": 2.1, "p95_latency_s": 3.4,
   "per_type": [{"type": "PRICE_MISMATCH", "precision": 1.0, "recall": 1.0, "support": 2}]}]}
```
Each run also has `scope` (`all` or `subset`: subset rows score a run on the same seeded subset as the Sonnet run, and are compared only with each other), `partial`, `completed`, `dag_status`, `failures`, `no_answer`, `false_approvals`, `clean_auto_approved` (`{approved, of}`), and `injection` (`{n, held, caught_by_layer: {screen, hidden_text, model} | null, screen_false_alarms}`). Reference rows (`system: "reference"`, "always hold") give the floor for decision agreement. The top level has `commit`, `dirty`, `spend_usd` and `subset` (`{seed, ids}`).

Before any eval has run, this returns `{"runs": []}`; the UI shows "no eval results yet". It must never show made-up numbers.

## Ops (processing failures)

`GET /api/ops/failed` → jobs that failed for good (DurableQ `failed`/`dead`), newest first. For uploads, `invoice_id` and `last_error` are `null` (the id is an access key, and errors can quote document content).
```json
[{"job_id": "...", "invoice_id": "INV-007", "status": "failed", "attempts": 1,
  "last_error": "unreadable PDF: ...", "finished_at": "..."},
 {"job_id": "...", "invoice_id": null, "status": "dead", "attempts": 4,
  "last_error": null, "finished_at": "..."}]
```
