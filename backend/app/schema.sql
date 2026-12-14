-- GSTPilot's own tables. DurableQ's tables (jobs, side_effects, ...) come from durableq.migrate.
-- Idempotent: applied at every startup.

CREATE EXTENSION IF NOT EXISTS vector;
-- ponytail: one file of CREATE ... IF NOT EXISTS while nothing is deployed; switch to numbered
-- migrations (like durableq/sql) once a production database holds data we must keep.

CREATE TABLE IF NOT EXISTS vendors (
    gstin      text PRIMARY KEY,
    name       text NOT NULL,
    state_code text NOT NULL,
    active     boolean NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    po_no        text PRIMARY KEY,
    vendor_gstin text NOT NULL REFERENCES vendors(gstin),
    po_date      date NOT NULL
);

CREATE TABLE IF NOT EXISTS po_lines (
    po_no    text NOT NULL REFERENCES purchase_orders(po_no),
    line_no  int  NOT NULL,
    item     text NOT NULL,
    hsn      text NOT NULL,
    unit     text NOT NULL,
    qty      numeric(14, 3) NOT NULL CHECK (qty > 0),
    rate     numeric(14, 2) NOT NULL CHECK (rate >= 0),
    gst_rate numeric(5, 2)  NOT NULL,
    PRIMARY KEY (po_no, line_no)
);

CREATE TABLE IF NOT EXISTS grns (
    grn_no        text PRIMARY KEY,
    po_no         text NOT NULL REFERENCES purchase_orders(po_no),
    received_date date NOT NULL
);

CREATE TABLE IF NOT EXISTS grn_lines (
    grn_no       text NOT NULL REFERENCES grns(grn_no),
    po_line_no   int  NOT NULL,
    qty_received numeric(14, 3) NOT NULL CHECK (qty_received >= 0),
    PRIMARY KEY (grn_no, po_line_no)
);

-- Our own registrations: an invoice must be addressed to one of these (AP-2.2).
CREATE TABLE IF NOT EXISTS buyer_gstins (
    gstin text PRIMARY KEY,
    name  text NOT NULL
);

-- One row per invoice document. Lifecycle:
--   queued -> processing -> approved | in_review   (system: auto-approve only when certain)
--   queued -> processing -> failed                  (bad document: see the job's DLQ entry)
--   queued | processing -> paused -> queued         (cost guard; the maintenance sweep resumes)
--   in_review -> approved | rejected                (a person decides: reviews table)
CREATE TABLE IF NOT EXISTS invoices (
    id           text PRIMARY KEY,               -- INV-001 for samples, U-<sha prefix> for uploads
    sha256       text NOT NULL UNIQUE,           -- same file = same invoice (and same job)
    source       text NOT NULL CHECK (source IN ('sample', 'upload')),
    filename     text NOT NULL,
    pdf          bytea NOT NULL,                 -- <= 2 MB; kept in Postgres: no disk on free hosts
    status       text NOT NULL DEFAULT 'queued' CHECK (status IN
                 ('queued', 'processing', 'approved', 'in_review', 'rejected', 'failed', 'paused')),
    job_id       uuid,                           -- DurableQ job processing it
    vendor_gstin text,
    vendor_name  text,
    invoice_no   text,
    identified_at timestamptz,                   -- when vendor + number were first known (AP-5.1)
    grand_total  numeric(14, 2),
    extraction   jsonb,                          -- Invoice + per-field confidence
    findings     jsonb,                          -- rule findings, each with a policy clause
    agent        jsonb,                          -- recommendation, explanation, cited clauses
    decision     text CHECK (decision IN ('approve', 'hold', 'reject')),  -- system outcome
    error        text,
    cost_usd     numeric(12, 6) NOT NULL DEFAULT 0, -- paid by this system (cached calls: $0)
    model_cost_usd numeric(12, 6),               -- what processing costs at list price
    latency_ms   int,                            -- model time (sum of sequential calls)
    created_at   timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
-- Duplicate check (AP-5.1): invoice numbers compared ignoring case, spaces and punctuation.
CREATE INDEX IF NOT EXISTS invoices_vendor_no_idx
    ON invoices (vendor_gstin, regexp_replace(upper(invoice_no), '[^A-Z0-9]', '', 'g'));
CREATE INDEX IF NOT EXISTS invoices_status_idx ON invoices (status, created_at DESC);
-- Quantity netting (AP-3.6) looks up earlier invoices by the PO they quote.
CREATE INDEX IF NOT EXISTS invoices_po_idx ON invoices ((extraction->'invoice'->>'po_no'));

-- The human approval queue (AP-1.3, AP-4.4). A business table, not the DLQ: an invoice here
-- was processed fine and needs a person's decision; a DLQ job is a processing failure.
CREATE TABLE IF NOT EXISTS reviews (
    invoice_id  text PRIMARY KEY REFERENCES invoices(id),
    reason      text NOT NULL,                   -- why a person must decide
    recommended text NOT NULL CHECK (recommended IN ('approve', 'hold', 'reject')),
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewer    text,
    note        text,                            -- required reason when deciding (AP-4.4)
    created_at  timestamptz NOT NULL DEFAULT now(),
    decided_at  timestamptz
);
CREATE INDEX IF NOT EXISTS reviews_pending_idx ON reviews (created_at) WHERE status = 'pending';

-- Append-only audit trail (AP-7.1): every step, with the DurableQ job and attempt behind it.
CREATE TABLE IF NOT EXISTS audit_log (
    id         bigserial PRIMARY KEY,
    invoice_id text NOT NULL REFERENCES invoices(id),
    at         timestamptz NOT NULL DEFAULT now(),
    actor      text NOT NULL,                    -- system | rules | model:<id> | user:<name>
    event      text NOT NULL,                    -- uploaded, extracted, checked, tool_call, ...
    detail     jsonb NOT NULL DEFAULT '{}',
    job_id     uuid,
    attempt    int
);
CREATE INDEX IF NOT EXISTS audit_log_invoice_idx ON audit_log (invoice_id, id);

-- Cost guard: dollars spent and reserved per UTC day (global, across all callers).
CREATE TABLE IF NOT EXISTS daily_spend (
    day      date PRIMARY KEY,
    spent    numeric(12, 6) NOT NULL DEFAULT 0,
    reserved numeric(12, 6) NOT NULL DEFAULT 0 CHECK (reserved >= 0)
);

-- Every paid model call: the cost log, and the response cache. Same request (model, prompt,
-- document, schema) = same cache_key = never paid twice (AP-7.2).
CREATE TABLE IF NOT EXISTS llm_calls (
    id                 bigserial PRIMARY KEY,
    cache_key          text NOT NULL UNIQUE,
    purpose            text NOT NULL,          -- extract | agent | baseline
    invoice_id         text,
    model              text NOT NULL,
    prompt_version     text NOT NULL,
    input_tokens       int NOT NULL,
    output_tokens      int NOT NULL,
    cache_read_tokens  int NOT NULL DEFAULT 0,
    cache_write_tokens int NOT NULL DEFAULT 0,
    cost_usd           numeric(12, 6) NOT NULL,
    latency_ms         int NOT NULL,
    job_id             uuid,                   -- DurableQ job that paid for it, if any
    attempt            int,
    response           jsonb NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now()
);

-- AP policy, one row per clause (AP-3.3, ...), for hybrid full-text + vector search.
CREATE TABLE IF NOT EXISTS policy_clauses (
    id        text PRIMARY KEY,
    title     text NOT NULL,
    body      text NOT NULL,
    tsv       tsvector GENERATED ALWAYS AS
              (to_tsvector('english', title || '. ' || body)) STORED,
    embedding vector(384) NOT NULL
);
CREATE INDEX IF NOT EXISTS policy_clauses_tsv_idx ON policy_clauses USING gin (tsv);
-- ~35 rows: a sequential scan beats an ANN index; add HNSW if this grows to thousands.
