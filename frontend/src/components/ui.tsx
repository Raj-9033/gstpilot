import type { ReactNode } from "react";
import type { ApiError, InvoiceStatus } from "@/lib/api";

const STATUS: Record<InvoiceStatus, { label: string; className: string }> = {
  approved: { label: "Approved", className: "bg-emerald-50 text-emerald-800 ring-emerald-600/30" },
  in_review: { label: "In review", className: "bg-amber-50 text-amber-900 ring-amber-600/30" },
  rejected: { label: "Rejected", className: "bg-red-50 text-red-800 ring-red-600/30" },
  failed: { label: "Failed", className: "bg-red-50 text-red-800 ring-red-600/30" },
  paused: { label: "Paused", className: "bg-slate-100 text-slate-700 ring-slate-500/30" },
  queued: { label: "Queued", className: "bg-sky-50 text-sky-800 ring-sky-600/30" },
  processing: { label: "Processing", className: "bg-sky-50 text-sky-800 ring-sky-600/30" },
};

export const STATUSES = Object.keys(STATUS) as InvoiceStatus[];
export const statusLabel = (s: InvoiceStatus) => STATUS[s]?.label ?? s;

export function StatusChip({ status }: { status: InvoiceStatus }) {
  const s = STATUS[status] ?? STATUS.paused;
  return (
    <span className={`inline-flex rounded px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${s.className}`}>
      {statusLabel(status)}
    </span>
  );
}

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-6">
      <h1 className="text-xl font-semibold text-slate-900">{title}</h1>
      {children && <p className="mt-1 max-w-3xl text-sm text-slate-600">{children}</p>}
    </header>
  );
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-slate-200 bg-white p-4">
      <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-700">{title}</h2>
      {children}
    </section>
  );
}

/** Loading / error / empty states shared by every data view. */
export function LoadState({
  loading,
  error,
  onRetry,
}: {
  loading: boolean;
  error?: ApiError;
  onRetry?: () => void;
}) {
  if (error) {
    return (
      <div role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">
        {error.message}{" "}
        {onRetry && (
          <button type="button" onClick={onRetry} className="font-medium underline">
            Try again
          </button>
        )}
      </div>
    );
  }
  return loading ? <p className="text-sm text-slate-500">Loading…</p> : null;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded border border-dashed border-slate-300 p-6 text-center text-sm text-slate-600">{children}</p>;
}

export const th = "px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-slate-600";
export const td = "px-3 py-2 align-top";

/** Bordered, horizontally scrollable table with a header row; children are the <tr> rows. */
export function TableCard({
  columns,
  rightAligned = [],
  busy,
  children,
}: {
  columns: string[];
  rightAligned?: string[];
  busy?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
      <table className="w-full text-sm" aria-busy={busy}>
        <thead className="border-b border-slate-200 bg-slate-50">
          <tr>
            {columns.map((c) => (
              <th key={c} className={`${th} ${rightAligned.includes(c) ? "text-right" : ""}`}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">{children}</tbody>
      </table>
    </div>
  );
}
