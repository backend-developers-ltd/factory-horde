const KEY_PREFIX = "facilitator.chat-draft.";

/**
 * Unsent chat messages, kept in the browser per project so that a refresh does not lose them.
 *
 * Storage can be unavailable, for example when the browser blocks site data; drafts are then kept only in memory.
 */
export const chatDraftStore = {
  read(projectId: string): string {
    try {
      return localStorage.getItem(KEY_PREFIX + projectId) ?? "";
    } catch {
      return "";
    }
  },

  write(projectId: string, text: string): void {
    try {
      if (text === "") {
        localStorage.removeItem(KEY_PREFIX + projectId);
      } else {
        localStorage.setItem(KEY_PREFIX + projectId, text);
      }
    } catch {
      // The draft stays in memory only.
    }
  },
};
