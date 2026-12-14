"use client";

import { useState } from "react";
import { ApiError, api, type Review } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { ClauseButton } from "./ClauseDialog";

const MIN_NOTE = 5; // AP-4.4: every decision records a written reason

export function ReviewPanel({
  invoiceId,
  needsToken,
  review,
  onDecided,
  onOpenClause,
}: {
  invoiceId: string;
  /** Uploaded invoices need the approver token; samples don't. */
  needsToken: boolean;
  review: Review;
  onDecided: () => void;
  onOpenClause: (id: string) => void;
}) {
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  // Held in memory only: never persisted or logged.
  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const decided = review.status !== "pending";

  // Explicit buttons, no form submission: pressing Enter in a field must never pick a decision.
  async function decide(decision: "approve" | "reject") {
    if (!reviewer.trim() || note.trim().length < MIN_NOTE) {
      return setError(`Enter your name and a reason of at least ${MIN_NOTE} characters (AP-4.4).`);
    }
    if (needsToken && !token) return setError("Enter the approver token.");
    setSubmitting(true);
    setError(null);
    try {
      await api.decide(invoiceId, { decision, reviewer: reviewer.trim(), note: note.trim() }, needsToken ? token : undefined);
      onDecided();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError("Someone already decided this invoice. Showing the recorded decision.");
        onDecided();
      } else {
        setError(err instanceof Error ? err.message : "Could not record the decision.");
      }
    } finally {
      setToken(""); // never keep the token past one attempt
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-3 text-sm">
      <p>
        <span className="text-slate-600">Why it needs a person:</span> {review.reason}.{" "}
        <span className="text-slate-600">Agent recommends:</span> <strong className="capitalize">{review.recommended}</strong>
      </p>

      {decided ? (
        <dl className="grid grid-cols-[8rem_1fr] gap-1 rounded border border-slate-200 bg-slate-50 p-3">
          <dt className="text-slate-600">Decision</dt>
          <dd className="font-medium capitalize">{review.status}</dd>
          <dt className="text-slate-600">Reviewer</dt>
          <dd>{review.reviewer ?? "—"}</dd>
          <dt className="text-slate-600">Reason</dt>
          <dd>{review.note ?? "—"}</dd>
          <dt className="text-slate-600">Decided</dt>
          <dd>{formatDateTime(review.decided_at)}</dd>
        </dl>
      ) : (
        <form onSubmit={(e) => e.preventDefault()} className="space-y-3">
          <div>
            <label htmlFor="reviewer" className="block font-medium">
              Your name
            </label>
            <input
              id="reviewer"
              required
              maxLength={80}
              value={reviewer}
              onChange={(e) => setReviewer(e.target.value)}
              autoComplete="name"
              className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
            />
          </div>
          <div>
            <label htmlFor="note" className="block font-medium">
              Reason for the decision
            </label>
            <p id="note-help" className="text-xs text-slate-600">
              Required, at least {MIN_NOTE} characters. Policy <ClauseButton id="AP-4.4" onOpen={onOpenClause} /> records
              the approver, the time and a written reason for every override, in the audit log.
            </p>
            <textarea
              id="note"
              required
              minLength={MIN_NOTE}
              maxLength={1000}
              rows={3}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              aria-describedby="note-help"
              className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
            />
          </div>
          {needsToken && (
            <div>
              <label htmlFor="approver-token" className="block font-medium">
                Approver token
              </label>
              <p id="token-help" className="text-xs text-slate-600">
                Uploaded invoices can only be decided by an approver (policy{" "}
                <ClauseButton id="AP-1.3" onOpen={onOpenClause} />
                ); the demo&apos;s sample invoices don&apos;t need this.
              </p>
              <input
                id="approver-token"
                type="password"
                autoComplete="one-time-code"
                data-1p-ignore
                data-lpignore="true"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                aria-describedby="token-help"
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5"
              />
            </div>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => decide("approve")}
              disabled={submitting}
              className="rounded bg-emerald-700 px-3 py-1.5 font-medium text-white hover:bg-emerald-800 disabled:opacity-60"
            >
              Approve
            </button>
            <button
              type="button"
              onClick={() => decide("reject")}
              disabled={submitting}
              className="rounded bg-red-700 px-3 py-1.5 font-medium text-white hover:bg-red-800 disabled:opacity-60"
            >
              Reject
            </button>
          </div>
        </form>
      )}
      <p role="status" aria-live="polite" className="text-red-800">
        {error}
      </p>
    </div>
  );
}
