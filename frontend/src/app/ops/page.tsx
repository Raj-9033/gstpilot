"use client";

import Link from "next/link";
import { Empty, LoadState, PageHeader, td, th } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function OpsPage() {
  const { data, error, loading, reload } = useApi("ops", api.failedJobs);

  return (
    <>
      <PageHeader title="Failed jobs">
        The dead-letter view: processing jobs that failed for good (unreadable PDF, retries exhausted). These are system
        failures for an operator, separate from the human review queue, which holds invoices that processed fine but need
        a decision.
      </PageHeader>
      <LoadState loading={loading && !data} error={error} onRetry={reload} />
      {data?.length === 0 && <Empty>No failed jobs.</Empty>}
      {data && data.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="border-b border-slate-200 bg-slate-50">
              <tr>
                <th className={th}>Invoice</th>
                <th className={th}>Job</th>
                <th className={th}>Status</th>
                <th className={`${th} text-right`}>Attempts</th>
                <th className={th}>Last error</th>
                <th className={th}>Finished</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.map((j) => (
                <tr key={j.job_id}>
                  <td className={td}>
                    {j.invoice_id ? (
                      <Link href={`/invoices/${encodeURIComponent(j.invoice_id)}`} className="font-mono text-xs text-blue-700 hover:underline">
                        {j.invoice_id}
                      </Link>
                    ) : (
                      <span className="text-xs text-slate-600">uploaded file (private)</span>
                    )}
                  </td>
                  <td className={`${td} font-mono text-xs`}>{j.job_id}</td>
                  <td className={td}>{j.status}</td>
                  <td className={`${td} text-right tabular-nums`}>{j.attempts}</td>
                  <td className={`${td} font-mono text-xs text-red-800`}>{j.last_error ?? "—"}</td>
                  <td className={`${td} whitespace-nowrap text-slate-600`}>{formatDateTime(j.finished_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
