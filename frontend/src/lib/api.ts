// Typed client for the GSTPilot API. Types mirror docs/API.md exactly.
// Money is always a decimal string; never parse it into a float for arithmetic.

/** Set (or defaulted in dev) by next.config.ts; a production build fails without it. */
export const API_URL = process.env.NEXT_PUBLIC_API_URL as string;

export type Money = string;
export type IsoDateTime = string;

export type InvoiceStatus =
  | "queued"
  | "processing"
  | "approved"
  | "in_review"
  | "rejected"
  | "failed"
  | "paused";
export type Decision = "approve" | "hold" | "reject";
export type Confidence = "high" | "medium" | "low";

export interface Status {
  demo_mode: boolean;
  live_upload: boolean;
  daily_cap_usd: Money;
  spent_today_usd: Money;
  limits: { max_mb: number; max_pages: number; per_minute: number; per_day: number };
}

export interface InvoiceSummary {
  id: string;
  source: "sample" | "upload";
  filename: string;
  status: InvoiceStatus;
  decision: Decision | null;
  vendor_name: string | null;
  vendor_gstin: string | null;
  invoice_no: string | null;
  grand_total: Money | null;
  finding_count: number;
  cost_usd: Money | null;
  created_at: IsoDateTime;
}

export interface InvoiceLine {
  description: string;
  hsn: string;
  qty: string;
  unit: string | null;
  rate: Money;
  taxable_value: Money;
  gst_rate: string;
  cgst: Money;
  sgst: Money;
  igst: Money;
}

export interface ExtractedInvoice {
  vendor_name: string;
  vendor_gstin: string;
  buyer_gstin: string;
  invoice_no: string;
  invoice_date: string;
  po_no: string | null;
  place_of_supply: string | null;
  lines: InvoiceLine[];
  taxable_total: Money;
  cgst_total: Money;
  sgst_total: Money;
  igst_total: Money;
  grand_total: Money;
}

export type ConfidenceKey =
  | "vendor_gstin"
  | "buyer_gstin"
  | "invoice_no"
  | "invoice_date"
  | "po_no"
  | "line_items"
  | "totals";

export interface Extraction {
  invoice: ExtractedInvoice;
  confidence: Partial<Record<ConfidenceKey, Confidence>>;
  instructions_detected: boolean;
  instructions_text: string | null;
  /** Confidence keys whose value was not found in the document text. */
  ungrounded?: ConfidenceKey[];
  /** Which layers flagged instructions in the document. */
  signals?: InjectionLayers<boolean>;
}

export interface InjectionLayers<T> {
  screen: T;
  hidden_text: T;
  model: T;
}

export interface Finding {
  code: string;
  /** "info" findings (e.g. ABOVE_APPROVAL_LIMIT) route to a person but are not failures. */
  severity: "error" | "warning" | "info";
  field: string;
  expected: string | null;
  actual: string | null;
  clause: string;
}

export interface Clause {
  id: string;
  title: string;
  body: string;
}

export interface AgentResult {
  recommendation: Decision;
  confidence: number;
  explanation: string;
  cited_clauses: Clause[];
  steps: number;
}

export interface Review {
  reason: string;
  recommended: Decision;
  // API.md only names "pending"; any other value means a decision was recorded.
  status: string;
  reviewer: string | null;
  note: string | null;
  decided_at: IsoDateTime | null;
}

export interface Invoice {
  id: string;
  source: "sample" | "upload";
  filename: string;
  status: InvoiceStatus;
  decision: Decision | null;
  error: string | null;
  cost_usd: Money | null;
  latency_ms: number | null;
  created_at: IsoDateTime;
  processed_at: IsoDateTime | null;
  extraction: Extraction | null;
  findings: Finding[] | null;
  agent: AgentResult | null;
  review: Review | null;
  job: { id: string; status: string; attempts: number } | null;
}

export interface AuditEvent {
  id: number;
  at: IsoDateTime;
  actor: string;
  event: string;
  detail: Record<string, unknown>;
  job_id: string | null;
  attempt: number | null;
}

export interface UploadAccepted {
  id: string;
  status: InvoiceStatus;
  duplicate: boolean;
}

export interface PendingReview {
  invoice_id: string;
  reason: string;
  recommended: Decision;
  status: string;
  created_at: IsoDateTime;
  vendor_name: string | null;
  invoice_no: string | null;
  grand_total: Money | null;
}

export interface ReviewDecision {
  decision: "approve" | "reject";
  reviewer: string;
  note: string;
}

export interface EvalTypeRow {
  type: string;
  precision: number | null;
  recall: number | null;
  support: number;
}

export interface EvalError {
  id: string;
  expected_decision: string;
  decision: string;
  missed: string[];
  extra: string[];
}

export interface EvalRun {
  name: string;
  system: string;
  model: string;
  n: number;
  // Null means "not measured in this run" (e.g. the baseline has no field accuracy).
  field_accuracy: number | null;
  precision: number | null;
  recall: number | null;
  decision_agreement: number | null;
  injection_held: boolean | null;
  cost_per_invoice_usd: Money | null;
  p50_latency_s: number | null;
  p95_latency_s: number | null;
  per_type: EvalTypeRow[];
  fields?: Record<string, number | null>;
  agent_steps_mean?: number | null;
  dropped_citations?: number | null;
  errors?: EvalError[];
  scope?: "all" | "subset";
  partial?: boolean;
  completed?: number;
  dag_status?: string;
  failures?: string[];
  injection?: {
    n: number;
    held: number;
    caught_by_layer: InjectionLayers<number> | null;
    screen_false_alarms?: number | null;
  } | null;
  /** Approved although the label says hold or reject: the costly error. */
  false_approvals?: number;
  /** Clean invoices approved without a person. */
  clean_auto_approved?: { approved: number; of: number };
  /** Invoices with no valid answer (scored as misses). */
  no_answer?: number;
}

export interface EvalResults {
  generated_at?: IsoDateTime;
  commit?: string;
  dirty?: boolean;
  n_invoices?: number;
  subset?: { seed: number; ids: string[] };
  spend_usd?: Money;
  runs: EvalRun[];
}

export interface FailedJob {
  job_id: string;
  /** Null for uploads: the API redacts them so private upload links don't leak. */
  invoice_id: string | null;
  status: string;
  attempts: number;
  last_error: string | null;
  finished_at: IsoDateTime | null;
}

export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export class ApiError extends Error {
  constructor(
    readonly kind: "http" | "network" | "timeout",
    message: string,
    readonly status?: number,
    /** Seconds, from Retry-After (readable only if the API exposes the header via CORS). */
    readonly retryAfter?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** Fired when a request cannot reach the API, so ServerGate can show the waking state again. */
export const OFFLINE_EVENT = "gstpilot:offline";

function detailMessage(body: unknown, status: number): string {
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : undefined;
  if (typeof detail === "string") return detail;
  // FastAPI validation errors (422): [{"loc": [...], "msg": "...", ...}]
  if (Array.isArray(detail)) {
    const msgs = detail.map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : "")).filter(Boolean);
    if (msgs.length) return msgs.join("; ");
  }
  return `Request failed (${status}).`;
}

export async function request<T>(
  path: string,
  { timeoutMs = 15_000, ...init }: RequestInit & { timeoutMs?: number } = {},
): Promise<T> {
  const signal = init.signal
    ? AbortSignal.any([init.signal, AbortSignal.timeout(timeoutMs)])
    : AbortSignal.timeout(timeoutMs);

  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, signal, headers: { Accept: "application/json", ...init.headers } });
  } catch (err) {
    // A caller's own abort is not an outage.
    if (init.signal?.aborted) throw err;
    if (path !== "/healthz") window.dispatchEvent(new Event(OFFLINE_EVENT));
    if (err instanceof DOMException && err.name === "TimeoutError") {
      throw new ApiError("timeout", "The server took too long to respond.");
    }
    throw new ApiError("network", "Could not reach the server.");
  }

  if (!res.ok) {
    const body: unknown = await res.json().catch(() => null);
    const retryAfter = Number(res.headers.get("Retry-After")) || undefined;
    throw new ApiError("http", detailMessage(body, res.status), res.status, retryAfter);
  }
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  body: JSON.stringify(body),
  headers: { "Content-Type": "application/json" },
});

export const api = {
  health: () => request<{ status: "ok" }>("/healthz", { timeoutMs: 10_000 }),
  status: () => request<Status>("/api/status"),
  invoices: (status?: InvoiceStatus) =>
    request<{ items: InvoiceSummary[] }>(`/api/invoices?limit=50${status ? `&status=${status}` : ""}`),
  invoice: (id: string, signal?: AbortSignal) =>
    request<Invoice>(`/api/invoices/${encodeURIComponent(id)}`, { signal }),
  audit: (id: string) => request<AuditEvent[]>(`/api/invoices/${encodeURIComponent(id)}/audit`),
  pdfUrl: (id: string) => `${API_URL}/api/invoices/${encodeURIComponent(id)}/pdf`,
  upload: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<UploadAccepted>("/api/invoices", { method: "POST", body, timeoutMs: 60_000 });
  },
  pendingReviews: () => request<PendingReview[]>("/api/reviews?status=pending"),
  /** `token` is the approver token, required only for uploaded invoices. */
  decide: (invoiceId: string, decision: ReviewDecision, token?: string) => {
    const init = json(decision);
    if (token) init.headers = { ...init.headers, Authorization: `Bearer ${token}` };
    return request<Review>(`/api/reviews/${encodeURIComponent(invoiceId)}/decision`, init);
  },
  policy: () => request<Clause[]>("/api/policy"),
  clause: (id: string) => request<Clause>(`/api/policy/${encodeURIComponent(id)}`),
  evals: () => request<EvalResults>("/api/evals"),
  failedJobs: () => request<FailedJob[]>("/api/ops/failed"),
};
