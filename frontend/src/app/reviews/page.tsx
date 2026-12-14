"use client";

import Link from "next/link";
import { Empty, LoadState, PageHeader, td, th } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime, formatINR } from "@/lib/format";
import { useApi } from "@/lib/useApi";

export default function ReviewsPage() {
  const { data, error, loading, reload } = useApi("reviews", api.pendingReviews);

  return (
    <>
      <PageHeader title="Pending approvals">
        Invoices waiting for an AP approver, oldest first: anything with a finding, a low-confidence field or a total
        above ₹5,00,000 (policy AP-4).
      </PageHeader>
      <LoadState loading={loading && !data} error={error} onRetry={reload} />
      {data?.length === 0 && <Empty>Nothing is waiting for approval.</Empty>}
      {data && data.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="border-b border-slate-200 bg-slate-50">
              <tr>
                <th className={th}>Invoice</th>
                <th className={th}>Vendor</th>
                <th className={`${th} text-right`}>Total</th>
                <th className={th}>Reason</th>
                <th className={th}>Agent recommends</th>
                <th className={th}>Waiting since</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.map((r) => (
                <tr key={r.invoice_id} className="hover:bg-slate-50">
                  <td className={td}>
                    <Link href={`/invoices/${encodeURIComponent(r.invoice_id)}`} className="font-mono text-xs font-medium text-blue-700 hover:underline">
                      {r.invoice_no ?? r.invoice_id}
                    </Link>
                  </td>
                  <td className={td}>{r.vendor_name ?? "—"}</td>
                  <td className={`${td} text-right tabular-nums`}>{formatINR(r.grand_total)}</td>
                  <td className={td}>{r.reason}</td>
                  <td className={`${td} capitalize`}>{r.recommended}</td>
                  <td className={`${td} whitespace-nowrap text-slate-600`}>{formatDateTime(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
