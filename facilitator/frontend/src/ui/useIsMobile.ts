import { useSyncExternalStore } from "react";

/** Matches the phone layout breakpoint used by the stylesheets. */
const MOBILE_QUERY = "(max-width: 767px)";

function subscribe(onChange: () => void): () => void {
  const query = window.matchMedia(MOBILE_QUERY);
  query.addEventListener("change", onChange);
  return () => {
    query.removeEventListener("change", onChange);
  };
}

function isMobile(): boolean {
  return window.matchMedia(MOBILE_QUERY).matches;
}

/** True on phone-sized screens, for layouts that differ in content order and not only in style. */
export function useIsMobile(): boolean {
  return useSyncExternalStore(subscribe, isMobile);
}
