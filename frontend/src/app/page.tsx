"use client";

import Link from "next/link";
import { useState } from "react";
import { UploadCard } from "@/components/UploadCard";
import { Empty, LoadState, PageHeader, STATUSES, StatusChip, statusLabel, td, th } from "@/components/ui";
import { api, type InvoiceStatus } from "@/lib/api";
import { formatDateTime, formatINR, formatUSD } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function ReviewQueuePage() {
  const [filter, setFilter] = useState<InvoiceStatus | "">("");
  const { data, error, loading, reload } = useApi(`invoices:${filter}`, () => api.invoices(filter || undefined));

  return (
    <>
      <PageHeader title="Invoices">
        Every invoice is extracted by the model, checked by deterministic GST and 3-way-match rules, and sent to a person
        when anything is uncertain.
      </PageHeader>

      <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
        <section aria-labelledby="queue-heading" className="min-w-0">
          <div className="mb-3 flex items-center justify-between gap-3">
            <h2 id="queue-heading" className="font-semibold">
              Review queue
            </h2>
            <label className="flex items-center gap-2 text-sm">
              Status
              <select
                value={filter}
                onChange={(e) => setFilter(e.target.value as InvoiceStatus | "")}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="">All</option>
                {STATUSES.map((s) => (
                  <option key={s} value={s}>
                    {statusLabel(s)}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <LoadState loading={loading && !data} error={error} onRetry={reload} />
          {data && data.items.length === 0 && <Empty>No invoices{filter && ` with status “${statusLabel(filter)}”`}.</Empty>}
          {data && data.items.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
              <table className="w-full text-sm" aria-busy={loading}>
                <thead className="border-b border-slate-200 bg-slate-50">
                  <tr>
                    <th className={th}>Status</th>
                    <th className={th}>Vendor</th>
                    <th className={th}>Invoice no</th>
                    <th className={`${th} text-right`}>Total</th>
                    <th className={`${th} text-right`}>Findings</th>
                    <th className={`${th} text-right`}>Cost</th>
                    <th className={th}>Received</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.items.map((inv) => (
                    <tr key={inv.id} className="hover:bg-slate-50">
                      <td className={td}>
                        <StatusChip status={inv.status} />
                      </td>
                      <td className={td}>
                        <Link href={`/invoices/${encodeURIComponent(inv.id)}`} className="font-medium text-blue-700 hover:underline">
                          {inv.vendor_name ?? inv.filename}
                        </Link>
                        {inv.source === "upload" && <span className="ml-2 text-xs text-slate-500">(live upload)</span>}
                      </td>
                      <td className={`${td} font-mono text-xs`}>{inv.invoice_no ?? "—"}</td>
                      <td className={`${td} text-right tabular-nums`}>{formatINR(inv.grand_total)}</td>
                      <td className={`${td} text-right tabular-nums`}>{inv.finding_count}</td>
                      <td className={`${td} text-right tabular-nums text-slate-600`}>{formatUSD(inv.cost_usd)}</td>
                      <td className={`${td} whitespace-nowrap text-slate-600`}>{formatDateTime(inv.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <UploadCard />
      </div>
    </>
  );
}
