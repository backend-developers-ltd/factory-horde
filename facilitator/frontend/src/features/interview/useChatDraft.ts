import { useCallback, useState } from "react";
import { chatDraftStore } from "../../state/chatDraftStore";

/** The unsent chat message of a project, kept across page reloads. */
export function useChatDraft(projectId: string): [string, (text: string) => void] {
  const [draft, setDraftState] = useState(() => chatDraftStore.read(projectId));

  const setDraft = useCallback(
    (text: string) => {
      setDraftState(text);
      chatDraftStore.write(projectId, text);
    },
    [projectId],
  );

  return [draft, setDraft];
}
