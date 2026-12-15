"use client";

import { useEffect } from "react";
import { LoadState, PageHeader } from "@/components/ui";
import { api } from "@/lib/api";
import { useApi } from "@/lib/useApi";

export default function PolicyPage() {
  const { data, error, loading, reload } = useApi("policy", api.policy);

  // Clauses arrive after the first paint, so the browser's own jump to #AP-x.y has already missed.
  useEffect(() => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    if (data && id) document.getElementById(id)?.scrollIntoView();
  }, [data]);

  return (
    <>
      <PageHeader title="Accounts payable policy">
        The clauses GSTPilot checks against and cites. Link to any clause as /policy#AP-3.3.
      </PageHeader>
      <LoadState loading={loading} error={error} onRetry={reload} />
      {data && (
        <ol className="max-w-3xl space-y-3">
          {data.map((c) => (
            <li
              key={c.id}
              id={c.id}
              className="rounded-lg border border-slate-200 bg-white p-4 target:border-blue-500 target:ring-2 target:ring-blue-200"
            >
              <h2 className="font-semibold">
                <a href={`#${c.id}`} className="font-mono text-blue-700 hover:underline">
                  {c.id}
                </a>{" "}
                {c.title}
              </h2>
              <p className="mt-1 text-sm leading-relaxed text-slate-800">{withBold(c.body)}</p>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

/** The policy is markdown with **bold** terms; render those as <strong>, everything else as
 *  plain text (never as HTML). */
function withBold(text: string) {
  return text.split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part));
}
