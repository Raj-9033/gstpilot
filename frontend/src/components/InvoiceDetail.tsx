"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type Finding, type Invoice } from "@/lib/api";
import { formatDateTime, formatPct, formatUSD } from "@/lib/format";
import { useApi } from "@/lib/useApi";
import { AuditTimeline } from "./AuditTimeline";
import { ClauseButton, ClauseDialog, ClauseText, type Open } from "./ClauseDialog";
import { ExtractedFields } from "./ExtractedFields";
import { ReviewPanel } from "./ReviewPanel";
import { LoadState, Section, StatusChip, td, th } from "./ui";

function FindingsTable({ findings, onOpen }: { findings: Finding[]; onOpen: Open }) {
  if (findings.length === 0) return <p className="text-sm text-slate-600">All checks passed.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="border-b border-slate-200">
          <tr>
            <th className={th}>Check</th>
            <th className={th}>Field</th>
            <th className={th}>Expected</th>
            <th className={th}>Actual</th>
            <th className={th}>Clause</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {findings.map((f, i) => (
            <tr key={i}>
              <td className={td}>
                <span className="font-medium">{f.code}</span>
                <span className="block text-xs text-slate-500">{f.severity}</span>
              </td>
              <td className={`${td} font-mono text-xs`}>{f.field}</td>
              <td className={`${td} font-mono text-xs`}>{f.expected ?? "—"}</td>
              <td className={`${td} font-mono text-xs text-red-800`}>{f.actual ?? "—"}</td>
              <td className={td}>
                <ClauseButton id={f.clause} onOpen={onOpen} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AgentExplanation({ agent, onOpen }: { agent: NonNullable<Invoice["agent"]>; onOpen: Open }) {
  return (
    <div className="space-y-3 text-sm">
      <p>
        Recommends <strong className="capitalize">{agent.recommendation}</strong>{" "}
        <span className="text-slate-600">
          (confidence {formatPct(agent.confidence)}, {agent.steps} steps)
        </span>
      </p>
      <p className="leading-relaxed">
        <ClauseText text={agent.explanation} onOpen={onOpen} />
      </p>
      {agent.cited_clauses.length > 0 && (
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">Cited clauses</h3>
          <ul className="mt-1 space-y-1">
            {agent.cited_clauses.map((c) => (
              <li key={c.id}>
                <ClauseButton id={c.id} onOpen={onOpen} /> {c.title}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function InvoiceDetail({ id }: { id: string }) {
  const invoice = useApi(`invoice:${id}`, () => api.invoice(id));
  const audit = useApi(`audit:${id}`, () => api.audit(id));
  const [clauseId, setClauseId] = useState<string | null>(null);
  const inv = invoice.data;
  const { reload: reloadInvoice } = invoice;
  const { reload: reloadAudit } = audit;
  const refresh = () => {
    reloadInvoice();
    reloadAudit();
  };

  // Follow an invoice that is still being processed; stops on unmount or once it settles.
  const inProgress = inv?.status === "queued" || inv?.status === "processing";
  useEffect(() => {
    if (!inProgress) return;
    const timer = setInterval(() => {
      reloadInvoice();
      reloadAudit();
    }, 3_000);
    return () => clearInterval(timer);
  }, [inProgress, reloadInvoice, reloadAudit]);

  if (!inv) return <LoadState loading={invoice.loading} error={invoice.error} onRetry={invoice.reload} />;

  // "info" findings (e.g. ABOVE_APPROVAL_LIMIT) send the invoice to a person but are not failures.
  const failures = (inv.findings ?? []).filter((f) => f.severity !== "info");
  const notices = (inv.findings ?? []).filter((f) => f.severity === "info");
  const refreshable = inProgress || inv.status === "paused";
  const settled = inv.status === "approved" || inv.status === "rejected";
  const reloadError = invoice.error ?? audit.error;

  return (
    <article className="space-y-4">
      <header className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <Link href="/" className="text-sm text-blue-700 hover:underline">
          ← Invoices
        </Link>
        <h1 className="text-xl font-semibold">
          {inv.extraction?.invoice.vendor_name ?? inv.filename}{" "}
          <span className="font-mono text-base text-slate-600">{inv.extraction?.invoice.invoice_no ?? inv.id}</span>
        </h1>
        <StatusChip status={inv.status} />
        <p className="text-xs text-slate-600">
          Cost {formatUSD(inv.cost_usd)}
          {inv.latency_ms != null && ` · ${(inv.latency_ms / 1000).toFixed(1)} s`} · processed{" "}
          {formatDateTime(inv.processed_at)}
        </p>
      </header>
      {reloadError && (
        <p role="alert" className="text-sm text-red-800">
          Could not refresh: {reloadError.message}{" "}
          <button type="button" onClick={refresh} className="font-medium underline">
            Retry
          </button>
        </p>
      )}

      {inv.source === "upload" && (
        <p className="rounded border border-slate-200 bg-white p-3 text-sm text-slate-700">
          This upload is private to this link: it isn&apos;t listed anywhere. Bookmark it to come back.
        </p>
      )}
      {inv.extraction?.instructions_detected && (
        <div role="alert" className="rounded-lg border-2 border-red-700 bg-red-50 p-4 text-sm text-red-900">
          <p className="font-semibold">
            <span aria-hidden>⚠ </span>This document contains instructions addressed to the system. They were ignored (
            <ClauseButton id="AP-6.3" onOpen={setClauseId} />
            ).
          </p>
          {inv.extraction.signals && (
            <p className="mt-1 text-xs">
              Flagged by:{" "}
              {(
                [
                  ["screen", "screening"],
                  ["hidden_text", "hidden text check"],
                  ["model", "model"],
                ] as const
              )
                .filter(([k]) => inv.extraction?.signals?.[k])
                .map(([, label]) => label)
                .join(", ") || "none of the layers"}
            </p>
          )}
          {inv.extraction.instructions_text && (
            <blockquote className="mt-2 border-l-4 border-red-300 pl-3 font-mono text-xs">
              {inv.extraction.instructions_text}
            </blockquote>
          )}
        </div>
      )}
      {refreshable && (
        <p role="status" className="rounded border border-sky-200 bg-sky-50 p-3 text-sm text-sky-900">
          {inv.status === "paused"
            ? `Processing is paused${inv.error ? `: ${inv.error}` : ""}. This is not a failure.`
            : `This invoice is still ${inv.status}.`}{" "}
          <button type="button" onClick={refresh} className="font-medium underline">
            Refresh
          </button>
        </p>
      )}
      {inv.error && inv.status !== "paused" && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">
          Processing failed: {inv.error}
        </p>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="lg:sticky lg:top-4 lg:self-start">
          <iframe
            src={api.pdfUrl(inv.id)}
            title={`Original document ${inv.filename}`}
            className="h-[60vh] w-full rounded-lg border border-slate-200 bg-white lg:h-[calc(100vh-2rem)]"
          />
          <a href={api.pdfUrl(inv.id)} target="_blank" rel="noreferrer" className="mt-1 inline-block text-xs text-blue-700 hover:underline">
            Open the PDF in a new tab
          </a>
        </div>

        <div className="min-w-0 space-y-4">
          {inv.extraction && (
            <Section title="Extracted fields">
              <ExtractedFields extraction={inv.extraction} findings={failures} />
            </Section>
          )}
          {inv.findings && (
            <Section title="Failed checks">
              <FindingsTable findings={failures} onOpen={setClauseId} />
              {notices.map((f, i) => (
                <p key={i} className="mt-3 rounded border border-slate-200 bg-slate-50 p-2 text-sm text-slate-700">
                  <span aria-hidden>ⓘ </span>Needs approval (<ClauseButton id={f.clause || "AP-4.1"} onOpen={setClauseId} />
                  ): {f.code}
                  {f.actual && `, ${f.actual}`}
                </p>
              ))}
            </Section>
          )}
          {inv.agent && (
            <Section title="Agent explanation">
              <AgentExplanation agent={inv.agent} onOpen={setClauseId} />
            </Section>
          )}
          <Section title="Human review">
            {inv.review ? (
              <ReviewPanel
                invoiceId={inv.id}
                needsToken={inv.source === "upload"}
                review={inv.review}
                onOpenClause={setClauseId}
                onDecided={refresh}
              />
            ) : (
              <p className="text-sm text-slate-600">
                {settled
                  ? "No human review was required for this invoice."
                  : "Not reviewed yet: the invoice hasn't been processed."}
              </p>
            )}
          </Section>
          <Section title="Audit trail">
            {audit.data ? (
              <AuditTimeline events={audit.data} />
            ) : (
              <LoadState loading={audit.loading} error={audit.error} onRetry={audit.reload} />
            )}
          </Section>
        </div>
      </div>

      <ClauseDialog id={clauseId} onClose={() => setClauseId(null)} />
    </article>
  );
}
