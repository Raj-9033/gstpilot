"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type DragEvent } from "react";
import { ApiError, api, type Status } from "@/lib/api";
import { formatUSD } from "@/lib/format";
import { useApi } from "@/lib/useApi";

type Message = { tone: "info" | "error"; text: string };

const POLL_MS = 2_000;
const POLL_LIMIT_MS = 180_000;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function validate(file: File, maxMb: number): Promise<string | null> {
  const looksPdf = file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
  if (!looksPdf) return "Only PDF files are accepted.";
  if (file.size > maxMb * 1024 * 1024) return `This file is larger than ${maxMb} MB.`;
  if ((await file.slice(0, 5).text()) !== "%PDF-") return "This file does not look like a valid PDF.";
  return null;
}

function uploadError(err: unknown, limits?: Status["limits"]): string {
  if (!(err instanceof ApiError) || err.kind !== "http") {
    return err instanceof Error ? err.message : "Upload failed.";
  }
  switch (err.status) {
    case 413:
      return `Too large: ${err.message}${limits ? ` (limit ${limits.max_mb} MB, ${limits.max_pages} pages).` : ""}`;
    case 415:
      return "Only PDF files are accepted.";
    case 429: {
      const wait = err.retryAfter ? ` Try again in ${err.retryAfter} s.` : " Try again later.";
      const caps = limits ? ` (${limits.per_minute} per minute, ${limits.per_day} per day per visitor)` : "";
      return `Upload limit reached${caps}.${wait}`;
    }
    case 503:
      return `Live processing is unavailable: ${err.message} The sample invoices still work.`;
    default:
      return err.message;
  }
}

function disabledReason(status: Status): string | null {
  if (status.live_upload) return null;
  return Number(status.spent_today_usd) >= Number(status.daily_cap_usd)
    ? `Today's live budget (${formatUSD(status.daily_cap_usd)}) is used up. Uploads reopen tomorrow; the sample invoices still work.`
    : "Live processing is not configured on this server. The sample invoices still work.";
}

export function UploadCard() {
  const router = useRouter();
  const status = useApi("status", api.status);
  const inputRef = useRef<HTMLInputElement>(null);
  const mounted = useRef(true);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const limits = status.data?.limits;
  const blocked = status.data ? disabledReason(status.data) : null;
  const disabled = busy || !status.data || blocked !== null;

  async function waitUntilProcessed(id: string) {
    const deadline = Date.now() + POLL_LIMIT_MS;
    while (mounted.current && Date.now() < deadline) {
      const invoice = await api.invoice(id);
      if (invoice.status !== "queued" && invoice.status !== "processing") return true;
      setMessage({ tone: "info", text: `Status: ${invoice.status}. Extracting fields and running checks…` });
      await sleep(POLL_MS);
    }
    return false;
  }

  async function submit(file: File | undefined) {
    if (!file || disabled) return;
    const problem = await validate(file, limits?.max_mb ?? 2);
    if (problem) return setMessage({ tone: "error", text: problem });

    setBusy(true);
    setMessage({ tone: "info", text: `Uploading ${file.name}…` });
    try {
      const accepted = await api.upload(file);
      setMessage({
        tone: "info",
        text: accepted.duplicate
          ? "Already processed, not charged again. Opening the existing result…"
          : "Uploaded. Extracting fields and running checks…",
      });
      if (await waitUntilProcessed(accepted.id)) {
        router.push(`/invoices/${encodeURIComponent(accepted.id)}`);
      } else if (mounted.current) {
        setMessage({ tone: "error", text: `Still processing after 3 minutes. Check invoice ${accepted.id} in the list later.` });
      }
    } catch (err) {
      setMessage({ tone: "error", text: uploadError(err, limits) });
      if (err instanceof ApiError && err.status === 503) status.reload();
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    void submit(e.dataTransfer.files[0]);
  }

  return (
    <section aria-labelledby="try-live" className="rounded-lg border border-slate-200 bg-white p-4">
      <h2 id="try-live" className="font-semibold">
        Try live
      </h2>
      <p className="mt-1 text-sm text-slate-600">
        Upload your own GST invoice. PDF only, up to {limits?.max_mb ?? 2} MB
        {limits && `, ${limits.max_pages} pages`}. It is processed by the live model.
      </p>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={`mt-3 flex flex-col items-center gap-2 rounded border-2 border-dashed p-6 text-center text-sm ${
          dragging ? "border-blue-500 bg-blue-50" : "border-slate-300"
        } ${disabled ? "opacity-60" : ""}`}
      >
        <span className="text-slate-600">Drag a PDF here, or</span>
        <button
          type="button"
          disabled={disabled}
          onClick={() => inputRef.current?.click()}
          className="rounded bg-slate-900 px-3 py-1.5 font-medium text-white hover:bg-slate-700 disabled:cursor-not-allowed disabled:bg-slate-400"
        >
          {busy ? "Working…" : "Choose a PDF"}
        </button>
        <input
          ref={inputRef}
          type="file"
          accept="application/pdf,.pdf"
          className="hidden"
          aria-label="Invoice PDF"
          onChange={(e) => void submit(e.target.files?.[0])}
        />
      </div>

      {blocked && <p className="mt-2 text-sm text-amber-900">{blocked}</p>}
      {status.error && <p className="mt-2 text-sm text-red-800">Could not load upload limits: {status.error.message}</p>}
      {status.data && (
        <p className="mt-2 text-xs text-slate-500">
          Live budget today: {formatUSD(status.data.spent_today_usd)} of {formatUSD(status.data.daily_cap_usd)} used.
        </p>
      )}

      <p
        aria-live="polite"
        role="status"
        className={`mt-2 min-h-5 text-sm ${message?.tone === "error" ? "text-red-800" : "text-slate-700"}`}
      >
        {message?.text}
      </p>
    </section>
  );
}
