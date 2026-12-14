# GSTPilot

AI agent for Indian GST invoice reconciliation: Claude extracts invoice fields, deterministic
rules (GSTIN checksum, CGST/SGST/IGST, 3-way PO–GRN–invoice match) decide, and anything
uncertain goes to a human approver. Background jobs run on [DurableQ](https://github.com/Raj-9033/durableq).

Work in progress.

## Quick start

```bash
docker compose up -d --build   # Postgres 16 + pgvector on :5434, API on :8001
uv sync
uv run pytest
```
