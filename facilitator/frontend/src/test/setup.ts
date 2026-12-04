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

beforeEach(() => {
  setViewport("desktop");
  vi.spyOn(window, "scrollTo").mockImplementation(vi.fn());
  document.cookie = `csrftoken=${CSRF_TOKEN}`;
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});
