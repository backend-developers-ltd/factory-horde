import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import { CSRF_TOKEN } from "./fakeApi";
import { setViewport } from "./viewport";

const FOCUSABLE = "button:enabled, [href], input:enabled, select:enabled, textarea:enabled, summary, [tabindex]";

// jsdom implements neither modal dialogs nor scrolling. Like browsers, showModal focuses the first focusable element.
HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
  this.setAttribute("open", "");
  this.querySelector<HTMLElement>(FOCUSABLE)?.focus();
};
HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
  this.removeAttribute("open");
  this.dispatchEvent(new Event("close"));
};
Element.prototype.scrollIntoView = vi.fn();

// jsdom does no layout: every element is 720 × 320 pixels, so charts, which measure their container, have room to draw.
Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 720 });
Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => 320 });

/** Charts measure their container when it is first observed; jsdom has no ResizeObserver, and sizes never change. */
class FixedResizeObserver implements ResizeObserver {
  readonly #callback: ResizeObserverCallback;

  constructor(callback: ResizeObserverCallback) {
    this.#callback = callback;
  }

  observe(target: Element): void {
    const contentRect = DOMRectReadOnly.fromRect({ width: 720, height: 320 });
    this.#callback([{ target, contentRect } as ResizeObserverEntry], this);
  }

  unobserve(): void {
    // Nothing to stop: sizes never change.
  }

  disconnect(): void {
    // Nothing to stop: sizes never change.
  }
}
globalThis.ResizeObserver = FixedResizeObserver;

beforeEach(() => {
  setViewport("desktop");
  vi.spyOn(window, "scrollTo").mockImplementation(vi.fn());
  document.cookie = `csrftoken=${CSRF_TOKEN}`;
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});
