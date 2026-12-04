import { useEffect, useRef } from "react";

/**
 * Calls `onHide` once each time the page is hidden or closed.
 *
 * Browsers may freeze or discard a hidden page without further events, so this is the last moment at which
 * pending work can still be sent.
 */
export function usePageHide(onHide: () => void): void {
  const onHideRef = useRef(onHide);

  useEffect(() => {
    onHideRef.current = onHide;
  }, [onHide]);

  useEffect(() => {
    // Closing a visible page fires `visibilitychange` and then `pagehide`, but some browsers fire only `pagehide`;
    // a page they restore from the back-forward cache never reports becoming visible, so `pageshow` rearms.
    let reported = false;
    const report = () => {
      if (!reported) {
        reported = true;
        onHideRef.current();
      }
    };
    const rearm = () => {
      reported = false;
    };
    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        report();
      } else {
        rearm();
      }
    };
    window.addEventListener("pagehide", report);
    window.addEventListener("pageshow", rearm);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      window.removeEventListener("pagehide", report);
      window.removeEventListener("pageshow", rearm);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, []);
}
