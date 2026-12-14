import type { AuditEvent } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

export function AuditTimeline({ events }: { events: AuditEvent[] }) {
  if (events.length === 0) return <p className="text-sm text-slate-600">No audit events yet.</p>;
  return (
    <ol className="space-y-3 border-l border-slate-200 pl-4 text-sm">
      {events.map((e) => (
        <li key={e.id} className="relative">
          <span aria-hidden className="absolute -left-[1.3rem] top-1.5 size-2 rounded-full bg-slate-400" />
          <p>
            <span className="font-medium">{e.event}</span> <span className="text-slate-600">by {e.actor}</span>
          </p>
          <p className="text-xs text-slate-500">
            <time dateTime={e.at}>{formatDateTime(e.at)}</time>
            {e.job_id && ` · job ${e.job_id.slice(0, 8)}`}
            {e.attempt != null && ` · attempt ${e.attempt}`}
          </p>
          {Object.keys(e.detail).length > 0 && (
            <dl className="mt-1 flex flex-wrap gap-x-4 font-mono text-xs text-slate-700">
              {Object.entries(e.detail).map(([k, v]) => (
                <div key={k}>
                  <dt className="inline text-slate-500">{k}: </dt>
                  <dd className="inline">{typeof v === "string" ? v : JSON.stringify(v)}</dd>
                </div>
              ))}
            </dl>
          )}
        </li>
      ))}
    </ol>
  );
}
