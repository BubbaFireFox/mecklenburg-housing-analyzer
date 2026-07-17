"use client";

import { useEffect, useState } from "react";

export type AsyncState<T> =
  | { status: "loading" }
  | { status: "error"; error: Error }
  | { status: "ready"; data: T };

// Minimal data-loading hook: one fetcher, honest loading/error/ready states. No caching layer,
// no library — the dashboard reads a fixed set of aggregate endpoints once per tab mount.
export function useAsync<T>(fetcher: () => Promise<T>, deps: readonly unknown[] = []): AsyncState<T> {
  const [state, setState] = useState<AsyncState<T>>({ status: "loading" });

  useEffect(() => {
    let cancelled = false;
    // Reset to loading asynchronously so we don't call setState synchronously in the effect body
    // (avoids a cascading render; the microtask still lands before any fetch resolves).
    queueMicrotask(() => {
      if (!cancelled) setState({ status: "loading" });
    });
    fetcher()
      .then((data) => {
        if (!cancelled) setState({ status: "ready", data });
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setState({ status: "error", error: error instanceof Error ? error : new Error(String(error)) });
        }
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return state;
}
