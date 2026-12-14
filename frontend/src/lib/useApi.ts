"use client";

import { createContext, use, useCallback, useEffect, useEffectEvent, useState } from "react";
import { ApiError } from "./api";

/** False until ServerGate has seen /healthz answer; requests wait for it instead of timing out. */
export const ServerReady = createContext(false);

interface Result<T> {
  key: string;
  data?: T;
  error?: ApiError;
}

/**
 * Loads `load()` whenever `key` changes (or on `reload()`). Keeps the previous data while
 * reloading so tables don't flash. `key` identifies the request, e.g. the URL it hits.
 */
export function useApi<T>(key: string, load: () => Promise<T>) {
  const [nonce, setNonce] = useState(0);
  const [result, setResult] = useState<Result<T>>({ key: "" });
  const ready = use(ServerReady);
  const run = useEffectEvent(load);
  const requestKey = ready ? `${key}#${nonce}` : "";

  useEffect(() => {
    if (!requestKey) return;
    let live = true;
    run().then(
      (data) => live && setResult({ key: requestKey, data }),
      (err: unknown) =>
        live &&
        setResult((prev) => ({
          key: requestKey,
          data: prev.data,
          error: err instanceof ApiError ? err : new ApiError("network", String(err)),
        })),
    );
    return () => {
      live = false;
    };
  }, [requestKey]);

  const settled = requestKey !== "" && result.key === requestKey;
  return {
    data: result.data,
    error: settled ? result.error : undefined,
    loading: !settled,
    reload: useCallback(() => setNonce((n) => n + 1), []),
  };
}
