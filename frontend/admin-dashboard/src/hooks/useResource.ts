import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";

export type Resource<T> =
  | { state: "loading" }
  | { state: "ready"; data: T }
  | { state: "error"; error: ApiError };

/** Loads on mount and whenever `deps` change; stale responses are ignored; `reload()` retries. */
export function useResource<T>(load: (signal: AbortSignal) => Promise<T>, deps: readonly unknown[]): [Resource<T>, () => void] {
  const [res, setRes] = useState<Resource<T>>({ state: "loading" });
  const [tick, setTick] = useState(0);
  const loader = useRef(load);
  useEffect(() => {
    loader.current = load;
  });
  const soft = useRef(false);
  useEffect(() => {
    const ctl = new AbortController();
    // A manual reload keeps showing the current data (no spinner flash, no lost form state) until the new data arrives.
    const keep = soft.current;
    soft.current = false;
     
    setRes((prev) => (keep && prev.state === "ready" ? prev : { state: "loading" }));
    loader
      .current(ctl.signal)
      .then((data) => {
        if (!ctl.signal.aborted) setRes({ state: "ready", data });
      })
      .catch((e: unknown) => {
        if (ctl.signal.aborted) return;
        setRes({ state: "error", error: e instanceof ApiError ? e : new ApiError("network", 0) });
      });
    return () => ctl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, ...deps]);
  const reload = useCallback(() => {
    soft.current = true;
    setTick((t) => t + 1);
  }, []);
  return [res, reload];
}
