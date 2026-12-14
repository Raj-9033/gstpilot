"use client";

import { useEffect, useState, type ReactNode } from "react";
import { OFFLINE_EVENT, api } from "@/lib/api";
import { ServerReady } from "@/lib/useApi";

type Phase = "checking" | "waking" | "ready" | "down";

const SLOW_MS = 2_000; // show the waking message if /healthz hasn't answered by then
const GIVE_UP_MS = 90_000; // Render free-tier cold starts take about a minute
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/**
 * Waits for /healthz (retrying with exponential backoff) before data loads. Children still render,
 * hidden, so the static shell is complete; useApi holds requests until ServerReady is true.
 */
export function ServerGate({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<Phase>("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const slow = setTimeout(() => setPhase((p) => (p === "checking" ? "waking" : p)), SLOW_MS);

    (async () => {
      const start = Date.now();
      for (let delay = 1_000; !cancelled; delay = Math.min(delay * 2, 16_000)) {
        try {
          await api.health();
          if (!cancelled) setPhase("ready");
          return;
        } catch {
          if (cancelled) return;
          if (Date.now() - start > GIVE_UP_MS) return setPhase("down");
          setPhase("waking");
          await sleep(delay);
        }
      }
    })().finally(() => clearTimeout(slow));

    return () => {
      cancelled = true;
      clearTimeout(slow);
    };
  }, [attempt]);

  const ready = phase === "ready";
  const retry = () => {
    setPhase("checking");
    setAttempt((a) => a + 1);
  };

  // The free tier sleeps again after ~15 idle minutes: any failed request re-arms the gate.
  useEffect(() => {
    if (!ready) return;
    window.addEventListener(OFFLINE_EVENT, retry);
    return () => window.removeEventListener(OFFLINE_EVENT, retry);
  }, [ready]);
  return (
    <ServerReady value={ready}>
      {!ready && <WakingNotice phase={phase} onRetry={retry} />}
      <div hidden={!ready}>{children}</div>
    </ServerReady>
  );
}

function WakingNotice({ phase, onRetry }: { phase: Exclude<Phase, "ready">; onRetry: () => void }) {
  return (
    <div role="status" aria-live="polite" className="mx-auto max-w-md py-24 text-center">
      {phase === "checking" && <p className="text-sm text-slate-500">Connecting to the server…</p>}
      {phase === "waking" && (
        <>
          <span aria-hidden className="mx-auto mb-4 block size-6 animate-spin rounded-full border-2 border-slate-300 border-t-slate-700" />
          <p className="font-medium text-slate-900">Waking the server… (free tier, about a minute)</p>
          <p className="mt-2 text-sm text-slate-600">The API sleeps when idle. This page loads as soon as it answers.</p>
        </>
      )}
      {phase === "down" && (
        <>
          <p className="font-medium text-slate-900">The server did not respond within 90 seconds.</p>
          <button
            type="button"
            onClick={onRetry}
            className="mt-4 rounded bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-700"
          >
            Try again
          </button>
        </>
      )}
    </div>
  );
}
