import { vi } from "vitest";

/** The user switches to another tab or app. */
export function hidePage(): void {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  document.dispatchEvent(new Event("visibilitychange"));
}

/** Browsers report a closed page as hidden first, then fire `pagehide`. */
export function closePage(): void {
  hidePage();
  window.dispatchEvent(new Event("pagehide"));
}

/** Some browsers fire only `pagehide` when a page is closed. */
export function closePageWithPageHideOnly(): void {
  window.dispatchEvent(new Event("pagehide"));
}

export function showPage(): void {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  document.dispatchEvent(new Event("visibilitychange"));
}

/** A page restored from the back-forward cache reports only `pageshow`. */
export function restorePageFromCache(): void {
  window.dispatchEvent(new Event("pageshow"));
}
