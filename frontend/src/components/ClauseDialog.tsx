"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";
import { api } from "@/lib/api";
import { useApi } from "@/lib/useApi";
import { LoadState } from "./ui";

export type Open = (clauseId: string) => void;

export function ClauseButton({ id, onOpen }: { id: string; onOpen: Open }) {
  return (
    <button
      type="button"
      onClick={() => onOpen(id)}
      aria-haspopup="dialog"
      className="font-mono text-blue-700 underline decoration-dotted underline-offset-2 hover:decoration-solid"
    >
      {id}
    </button>
  );
}

/** Renders text with every policy clause id (e.g. AP-3.3) as a button that opens the clause. */
export function ClauseText({ text, onOpen }: { text: string; onOpen: Open }) {
  return text.split(/(AP-\d+\.\d+)/).map((part, i) =>
    i % 2 ? <ClauseButton key={i} id={part} onOpen={onOpen} /> : part,
  );
}

/** Modal showing one clause from /api/policy/{id}. Native <dialog>: focus trap and Esc come for free. */
export function ClauseDialog({ id, onClose }: { id: string | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const clause = useApi(`clause:${id}`, () => (id ? api.clause(id) : Promise.resolve(null)));

  useEffect(() => {
    const dialog = ref.current;
    if (id && !dialog?.open) dialog?.showModal();
    if (!id && dialog?.open) dialog.close();
  }, [id]);

  const shown = clause.data?.id === id ? clause.data : null;

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      aria-labelledby="clause-title"
      className="m-auto w-[min(36rem,calc(100%-2rem))] rounded-lg p-0 shadow-xl backdrop:bg-slate-900/40"
    >
      <div className="p-5">
        <div className="flex items-start justify-between gap-4">
          <h2 id="clause-title" className="font-semibold">
            {shown ? `${shown.id} ${shown.title}` : id}
          </h2>
          <button
            type="button"
            onClick={() => ref.current?.close()}
            className="rounded px-2 text-slate-600 hover:bg-slate-100"
            aria-label="Close"
          >
            ✕
          </button>
        </div>
        <div className="mt-3 text-sm leading-relaxed text-slate-800">
          {shown ? <p>{shown.body}</p> : <LoadState loading={clause.loading} error={clause.error} onRetry={clause.reload} />}
        </div>
        {id && (
          <Link href={`/policy#${id}`} className="mt-4 inline-block text-sm text-blue-700 hover:underline">
            View in full policy
          </Link>
        )}
      </div>
    </dialog>
  );
}
