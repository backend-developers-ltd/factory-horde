import { useCallback, useEffect, useRef } from "react";

export interface DebouncedCallback {
  /** Starts the delay again; the callback runs once it passes. */
  schedule: () => void;
  /** Drops the pending call. */
  cancel: () => void;
}

/**
 * Calls `callback` once `delayMs` passes without a new `schedule`.
 *
 * A call still pending when the component unmounts runs immediately, so leaving the page section loses nothing.
 */
export function useDebouncedCallback(callback: () => void, delayMs: number): DebouncedCallback {
  const callbackRef = useRef(callback);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    callbackRef.current = callback;
  }, [callback]);

  const cancel = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const flush = useCallback(() => {
    if (timerRef.current !== null) {
      cancel();
      callbackRef.current();
    }
  }, [cancel]);

  const schedule = useCallback(() => {
    cancel();
    timerRef.current = window.setTimeout(flush, delayMs);
  }, [cancel, delayMs, flush]);

  useEffect(() => flush, [flush]);

  return { schedule, cancel };
}
