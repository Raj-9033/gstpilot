-- GSTPilot's own tables. DurableQ's tables (jobs, side_effects, ...) come from durableq.migrate.
-- Idempotent: applied at every startup.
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

-- One row per invoice document we have processed (or are processing).
CREATE TABLE IF NOT EXISTS invoices (
    id           text PRIMARY KEY,               -- e.g. INV-001, or upload-<sha prefix>
    sha256       text NOT NULL UNIQUE,           -- same file = same invoice
    vendor_gstin text,
    invoice_no   text,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS invoices_vendor_no_idx ON invoices (vendor_gstin, invoice_no);
