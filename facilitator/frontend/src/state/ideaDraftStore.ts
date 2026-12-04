import type { Project } from "../api/types";

const KEY_PREFIX = "facilitator.idea-draft.";

/** The app name and description typed on step 3. */
export type IdeaDraft = Pick<Project, "name" | "description">;

/** A step 3 draft with edits the facilitator has not saved. */
export interface StoredIdeaDraft {
  draft: IdeaDraft;
  /**
   * Every text the facilitator may have held when the draft was stored; once it holds any other text, the draft is
   * outdated.
   */
  bases: IdeaDraft[];
}

/**
 * Step 3 drafts with unsaved edits, kept in the browser per project so that a refresh right after typing does not
 * lose them.
 *
 * Storage can be unavailable, for example when the browser blocks site data; drafts are then kept only in memory.
 */
export const ideaDraftStore = {
  /** Null when no draft is stored or the stored one cannot be read. */
  read(projectId: string): StoredIdeaDraft | null {
    try {
      const stored = localStorage.getItem(KEY_PREFIX + projectId);
      return stored === null ? null : parseStoredIdeaDraft(JSON.parse(stored));
    } catch {
      return null;
    }
  },

  write(projectId: string, stored: StoredIdeaDraft): void {
    try {
      localStorage.setItem(KEY_PREFIX + projectId, JSON.stringify(stored));
    } catch {
      // The draft stays in memory only.
    }
  },

  clear(projectId: string): void {
    try {
      localStorage.removeItem(KEY_PREFIX + projectId);
    } catch {
      // Without storage there is nothing to clear.
    }
  },
};

function parseStoredIdeaDraft(value: unknown): StoredIdeaDraft | null {
  if (typeof value !== "object" || value === null || !("draft" in value) || !isIdeaDraft(value.draft)) {
    return null;
  }
  if ("bases" in value && Array.isArray(value.bases) && value.bases.every(isIdeaDraft)) {
    return { draft: value.draft, bases: value.bases };
  }
  // Pages that predate `bases` stored the facilitator's copy alone as `base`.
  return "base" in value && isIdeaDraft(value.base) ? { draft: value.draft, bases: [value.base] } : null;
}

function isIdeaDraft(value: unknown): value is IdeaDraft {
  return (
    typeof value === "object" &&
    value !== null &&
    "name" in value &&
    typeof value.name === "string" &&
    "description" in value &&
    typeof value.description === "string"
  );
}
