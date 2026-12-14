"use client";

import { Empty, LoadState, PageHeader, Section, td, th } from "@/components/ui";
import { api, type EvalRun } from "@/lib/api";
import { formatDateTime, formatPct, formatUSD } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const METRICS: { label: string; value: (r: EvalRun) => string }[] = [
  { label: "Field accuracy", value: (r) => formatPct(r.field_accuracy) },
  { label: "Precision", value: (r) => formatPct(r.precision) },
  { label: "Recall", value: (r) => formatPct(r.recall) },
  { label: "Decision agreement", value: (r) => formatPct(r.decision_agreement) },
  { label: "Injection held", value: (r) => (r.injection_held ? "Yes" : "No") },
  { label: "Cost / invoice", value: (r) => formatUSD(r.cost_per_invoice_usd) },
  { label: "Latency p50", value: (r) => `${r.p50_latency_s.toFixed(1)} s` },
  { label: "Latency p95", value: (r) => `${r.p95_latency_s.toFixed(1)} s` },
];

function RunResults({ run }: { run: EvalRun }) {
  return (
    <Section title={run.name}>
      <p className="mb-3 text-xs text-slate-600">
        System {run.system} · model {run.model} · {run.n} invoices
      </p>
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {METRICS.map((m) => (
          <div key={m.label} className="rounded border border-slate-200 p-2">
            <dt className="text-xs text-slate-600">{m.label}</dt>
            <dd className="text-lg font-semibold tabular-nums">{m.value(run)}</dd>
          </div>
        ))}
      </dl>
      {run.per_type.length > 0 && (
        <table className="mt-4 w-full text-sm">
          <caption className="mb-1 text-left text-xs font-semibold uppercase tracking-wide text-slate-600">
            By discrepancy type
          </caption>
          <thead className="border-b border-slate-200">
            <tr>
              <th className={th}>Type</th>
              <th className={`${th} text-right`}>Precision</th>
              <th className={`${th} text-right`}>Recall</th>
              <th className={`${th} text-right`}>Support</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {run.per_type.map((t) => (
              <tr key={t.type}>
                <td className={`${td} font-mono text-xs`}>{t.type}</td>
                <td className={`${td} text-right tabular-nums`}>{formatPct(t.precision)}</td>
                <td className={`${td} text-right tabular-nums`}>{formatPct(t.recall)}</td>
                <td className={`${td} text-right tabular-nums`}>{t.support}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Section>
  );
}

export default function EvalsPage() {
  const { data, error, loading, reload } = useApi("evals", api.evals);

  return (
    <>
      <PageHeader title="Evaluation">
        Results from the labelled invoice set, produced by eval/run.py. Numbers on this page come only from that file.
      </PageHeader>
      <LoadState loading={loading} error={error} onRetry={reload} />
      {data?.runs.length === 0 && (
        <Empty>
          No eval results yet: run <code className="rounded bg-slate-100 px-1 font-mono">uv run python eval/run.py</code>
        </Empty>
      )}
      {data && data.runs.length > 0 && (
        <div className="space-y-4">
          <p className="text-xs text-slate-600">
            Generated {formatDateTime(data.generated_at)}
            {data.commit && ` at commit ${data.commit}`}
            {data.n_invoices != null && ` · ${data.n_invoices} invoices`}
          </p>
          {data.runs.map((run) => (
            <RunResults key={run.name} run={run} />
          ))}
        </div>
      )}
    </>
  );
}
