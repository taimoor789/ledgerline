"use client";

import { useCallback, useEffect, useRef, useState } from "react";

type State<T> = { status: "idle" | "busy" | "done" | "failed"; data?: T; error?: string };

// One request at a time: starting another, or leaving the page, cancels the last. `keep` stays on
// screen while the request runs and if it fails.
export function useCall<T>() {
  const [state, setState] = useState<State<T>>({ status: "idle" });
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);
  const run = useCallback(async (work: (signal: AbortSignal) => Promise<T>, keep?: T) => {
    current.current?.abort();
    const mine = new AbortController();
    current.current = mine;
    setState({ status: "busy", data: keep });
    try {
      const data = await work(mine.signal);
      if (!mine.signal.aborted) setState({ status: "done", data });
    } catch (e) {
      if (!mine.signal.aborted)
        setState({ status: "failed", data: keep, error: e instanceof Error ? e.message : String(e) });
    }
  }, []);
  return { ...state, run };
}
