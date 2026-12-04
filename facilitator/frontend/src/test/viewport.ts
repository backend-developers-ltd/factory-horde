import { vi } from "vitest";

const WIDTHS = { desktop: 1440, mobile: 390 } as const;

export type Viewport = keyof typeof WIDTHS;

/** Answers `matchMedia` width queries as a screen of the given size would; jsdom has no layout of its own. */
export function setViewport(viewport: Viewport): void {
  const width = WIDTHS[viewport];
  vi.stubGlobal("matchMedia", (query: string): MediaQueryList => new FixedMediaQueryList(query, width));
}

/** A media query on a screen whose size never changes, so it never fires `change`. */
class FixedMediaQueryList extends EventTarget implements MediaQueryList {
  readonly matches: boolean;
  readonly media: string;
  onchange = null;

  constructor(query: string, width: number) {
    super();
    const maxWidth = /max-width:\s*(\d+)px/.exec(query)?.[1];
    this.matches = maxWidth !== undefined && width <= Number(maxWidth);
    this.media = query;
  }

  addListener(): void {
    // Never called: the facilitator subscribes with addEventListener.
  }

  removeListener(): void {
    // Never called: the facilitator subscribes with addEventListener.
  }
}
