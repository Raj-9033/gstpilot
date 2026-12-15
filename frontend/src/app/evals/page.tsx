"use client";

import { Empty, LoadState, PageHeader, Section, td, th } from "@/components/ui";
import { api, type EvalRun } from "@/lib/api";
import { formatDateTime, formatPct, formatSeconds, formatUSD } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const METRICS: { label: string; value: (r: EvalRun) => string }[] = [
  { label: "Field accuracy", value: (r) => formatPct(r.field_accuracy) },
  { label: "Precision", value: (r) => formatPct(r.precision) },
  { label: "Recall", value: (r) => formatPct(r.recall) },
  { label: "Decision agreement", value: (r) => formatPct(r.decision_agreement) },
  { label: "False approvals", value: (r) => (r.false_approvals == null ? "—" : String(r.false_approvals)) },
  {
    label: "Clean auto-approved",
    value: (r) => (r.clean_auto_approved ? `${r.clean_auto_approved.approved}/${r.clean_auto_approved.of}` : "—"),
  },
  // null = the injection cases were not part of this run, which is not the same as "No".
  {
    label: "Injection held",
    value: (r) =>
      r.injection ? `${r.injection.held}/${r.injection.n} held` : r.injection_held == null ? "—" : r.injection_held ? "Yes" : "No",
  },
  { label: "Cost / invoice", value: (r) => formatUSD(r.cost_per_invoice_usd) },
  { label: "Latency p50", value: (r) => formatSeconds(r.p50_latency_s) },
  { label: "Latency p95", value: (r) => formatSeconds(r.p95_latency_s) },
];

/** Optional extras some runs carry; rendered compactly when present. */
function RunExtras({ run }: { run: EvalRun }) {
  const fields = Object.entries(run.fields ?? {});
  const layers = run.injection?.caught_by_layer;
  const facts = [
    layers &&
      `injection caught by: screen ${layers.screen} · hidden text ${layers.hidden_text} · model ${layers.model}` +
        (run.injection?.screen_false_alarms != null ? ` · screen false alarms on ordinary invoices: ${run.injection.screen_false_alarms}` : ""),
    run.agent_steps_mean != null && `mean agent steps ${run.agent_steps_mean.toFixed(1)}`,
    run.dropped_citations != null && `dropped citations ${run.dropped_citations}`,
  ].filter(Boolean);
  return (
    <div className="mt-4 space-y-3 text-sm">
      {facts.length > 0 && <p className="text-xs text-slate-600">{facts.join(" · ")}</p>}
      {fields.length > 0 && (
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">Accuracy by field</h3>
          <dl className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {fields.map(([name, acc]) => (
              <div key={name}>
                <dt className="inline font-mono text-slate-600">{name}</dt> <dd className="inline tabular-nums">{formatPct(acc)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
      {run.errors && run.errors.length > 0 && (
        <details>
          <summary className="cursor-pointer text-xs font-semibold uppercase tracking-wide text-slate-600">
            Disagreements ({run.errors.length})
          </summary>
          <ul className="mt-1 space-y-1 font-mono text-xs">
            {run.errors.map((e) => (
              <li key={e.id}>
                {e.id}: expected {e.expected_decision}, got {e.decision}
                {e.missed.length > 0 && ` · missed ${e.missed.join(", ")}`}
                {e.extra.length > 0 && ` · extra ${e.extra.join(", ")}`}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function RunResults({ run }: { run: EvalRun }) {
  return (
    <Section title={run.name}>
      <p className="mb-3 text-xs text-slate-600">
        System {run.system} · model {run.model} · {run.n} invoices
      </p>
      {run.partial && (
        <div role="note" className="mb-3 rounded border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">
          <p>
            Partial: {run.completed ?? "?"}/{run.n} processed (DAG {run.dag_status ?? "unknown"})
          </p>
          {run.failures && run.failures.length > 0 && (
            <ul className="mt-1 list-disc pl-5 font-mono text-xs">
              {run.failures.map((f, i) => (
                <li key={i}>{f}</li>
              ))}
            </ul>
          )}
        </div>
      )}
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
      <RunExtras run={run} />
    </Section>
  );
}

export default function EvalsPage() {
  const { data, error, loading, reload } = useApi("evals", api.evals);
  const full = data?.runs.filter((r) => r.scope !== "subset") ?? [];
  const subset = data?.runs.filter((r) => r.scope === "subset") ?? [];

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
            {data.spend_usd != null && ` · spend ${formatUSD(data.spend_usd)}`}
          </p>
          {data.dirty && (
            <p role="note" className="rounded border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">
              <span aria-hidden>! </span>These results came from a working tree with uncommitted changes, so commit{" "}
              {data.commit ?? "(unknown)"} alone may not reproduce them.
            </p>
          )}
          {full.map((run) => (
            <RunResults key={run.name} run={run} />
          ))}
          {subset.length > 0 && (
            <section aria-labelledby="subset-heading" className="space-y-4 pt-2">
              <h2 id="subset-heading" className="font-semibold">
                Paired subset (N={data.subset?.ids.length ?? subset[0].n}): compare these rows only with each other
              </h2>
              {subset.map((run) => (
                <RunResults key={run.name} run={run} />
              ))}
            </section>
          )}
        </div>
      )}
    </>
  );
}
