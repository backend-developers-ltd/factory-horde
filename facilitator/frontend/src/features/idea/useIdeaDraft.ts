import { useEffect, useReducer, useRef, useState } from "react";
import type { Project } from "../../api/types";
import { useDebouncedCallback } from "../../hooks/useDebouncedCallback";
import { usePageHide } from "../../hooks/usePageHide";
import { ideaDraftStore, type IdeaDraft } from "../../state/ideaDraftStore";
import { useBeforeLeavingStep } from "../../state/leavingStep";
import {
  useSaveBeforeLeaving,
  useSaveLatestEdit,
  type ProjectEdit,
  type SaveOutcome,
  type SaveRequest,
  type SaveRequestListener,
} from "../../state/projectMutations";

/** How long typing must pause before the name and description are saved. */
export const AUTOSAVE_DELAY_MS = 800;

type IdeaEdit = ProjectEdit<IdeaDraft>;

export interface IdeaDraftEditor {
  draft: IdeaDraft;
  change: (field: keyof IdeaDraft, value: string) => void;
  /** Saves the draft at once instead of once typing pauses, and calls `onSaved` when the save succeeds. */
  save: (onSaved: () => void) => void;
  /** Whether a save started with `save` is running. */
  isSaving: boolean;
  /** Why the last save started with `save` failed, or null. */
  saveError: Error | null;
  /** Why the last automatic save failed, or null. */
  autosaveError: Error | null;
}

/**
 * The name and description on step 3.
 *
 * Only typing gives the draft unsaved edits. They are saved once typing pauses and before the wizard leaves the step,
 * and sent at once when the page is hidden or closed. Until the facilitator applies a save of the latest edit, the
 * draft is kept in the browser with every text the facilitator may hold: its copy as last seen and those of the saves
 * sent from this page. A reload restores the draft while the facilitator holds one of them. A draft without unsaved
 * edits follows the facilitator's copy, so a tab left open shows text saved in another tab.
 */
export function useIdeaDraft(project: Project): IdeaDraftEditor {
  const { id: projectId } = project;
  const serverCopy = { name: project.name, description: project.description };
  const [initial] = useState(() => restoreDraft(project));
  const [state, dispatch] = useReducer(reduceIdeaDraft, initial);
  if (!sameIdea(state.serverCopy, serverCopy)) {
    dispatch({ type: "serverCopyChanged", serverCopy });
  }
  const unsaved = hasUnsavedEdits(state);

  const latestEdit = useRef<IdeaEdit>({ changes: initial.draft, version: initial.version });
  useEffect(() => {
    latestEdit.current = { changes: state.draft, version: state.version };
  }, [state.draft, state.version]);

  const saveRequests: SaveRequestListener<IdeaEdit> = {
    sent: (request) => {
      dispatch({ type: "saveSent", request });
    },
    ended: (request, outcome) => {
      dispatch({ type: "saveEnded", request, outcome });
    },
  };
  const autosave = useSaveLatestEdit(projectId, latestEdit, saveRequests);
  const submission = useSaveLatestEdit(projectId, latestEdit, saveRequests);
  const saveBeforeLeaving = useSaveBeforeLeaving(projectId, saveRequests);
  const { mutate: saveLatest } = autosave;
  const scheduledSave = useDebouncedCallback(() => {
    saveLatest();
  }, AUTOSAVE_DELAY_MS);

  useEffect(() => {
    if (hasUnsavedEdits(initial)) {
      saveLatest();
    }
  }, [initial, saveLatest]);

  useEffect(() => {
    if (unsaved) {
      ideaDraftStore.write(projectId, { draft: state.draft, bases: possibleServerCopies(state) });
    } else {
      ideaDraftStore.clear(projectId);
    }
  }, [projectId, unsaved, state]);

  useBeforeLeavingStep(() => {
    scheduledSave.cancel();
    if (unsaved) {
      saveLatest();
    }
  });

  usePageHide(() => {
    scheduledSave.cancel();
    if (unsaved) {
      saveBeforeLeaving({ changes: state.draft, version: state.version });
    }
  });

  const change = (field: keyof IdeaDraft, value: string) => {
    dispatch({ type: "edited", field, value });
    scheduledSave.schedule();
  };

  const save = (onSaved: () => void) => {
    scheduledSave.cancel();
    submission.mutate(undefined, { onSuccess: onSaved });
  };

  return {
    draft: state.draft,
    change,
    save,
    isSaving: submission.isPending,
    saveError: submission.error,
    autosaveError: autosave.error,
  };
}

interface IdeaDraftState {
  draft: IdeaDraft;
  /** Counts the user's edits. */
  version: number;
  /**
   * The version of the save the facilitator applied last. An older save applied after a newer one most likely
   * overwrote it, so the draft then has unsaved edits again.
   */
  savedVersion: number;
  /** The facilitator's copy as last seen. */
  serverCopy: IdeaDraft;
  /**
   * Saves sent from this page whose text the facilitator may hold, in the order they were sent: those still on their
   * way, those that failed without an answer, and applied ones until the page sees the facilitator's copy change.
   */
  sentSaves: SentSave[];
}

interface SentSave {
  request: SaveRequest<IdeaEdit>;
  status: "pending" | "failed" | "applied";
}

type IdeaDraftEvent =
  | { type: "edited"; field: keyof IdeaDraft; value: string }
  | { type: "saveSent"; request: SaveRequest<IdeaEdit> }
  | { type: "saveEnded"; request: SaveRequest<IdeaEdit>; outcome: SaveOutcome }
  | { type: "serverCopyChanged"; serverCopy: IdeaDraft };

function reduceIdeaDraft(state: IdeaDraftState, event: IdeaDraftEvent): IdeaDraftState {
  switch (event.type) {
    case "edited":
      return { ...state, draft: { ...state.draft, [event.field]: event.value }, version: state.version + 1 };
    case "saveSent":
      return { ...state, sentSaves: [...state.sentSaves, { request: event.request, status: "pending" }] };
    case "saveEnded":
      return endSave(state, event.request, event.outcome);
    case "serverCopyChanged":
      return {
        ...state,
        serverCopy: event.serverCopy,
        draft: hasUnsavedEdits(state) ? state.draft : event.serverCopy,
        sentSaves: state.sentSaves.filter((save) => save.status !== "applied"),
      };
  }
}

function endSave(state: IdeaDraftState, request: SaveRequest<IdeaEdit>, outcome: SaveOutcome): IdeaDraftState {
  const sent = state.sentSaves.findIndex((save) => save.request === request);
  switch (outcome) {
    case "applied":
      return {
        ...state,
        savedVersion: request.edit.version,
        // Saves sent earlier that have ended were replaced by this one; those still on their way may yet replace it.
        sentSaves: withStatus(state.sentSaves, sent, "applied").filter(
          (save, index) => index >= sent || save.status === "pending",
        ),
      };
    case "rejected":
      return { ...state, sentSaves: state.sentSaves.filter((_, index) => index !== sent) };
    case "unknown":
      return { ...state, sentSaves: withStatus(state.sentSaves, sent, "failed") };
  }
}

function withStatus(saves: SentSave[], at: number, status: SentSave["status"]): SentSave[] {
  return saves.map((save, index) => (index === at ? { ...save, status } : save));
}

function hasUnsavedEdits(state: IdeaDraftState): boolean {
  return state.savedVersion < state.version;
}

/** The texts the facilitator may hold: its copy as last seen and those of the sent saves. */
function possibleServerCopies(state: IdeaDraftState): IdeaDraft[] {
  const copies = [state.serverCopy, ...state.sentSaves.map((save) => save.request.edit.changes)];
  return copies.filter((copy, index) => copies.findIndex((other) => sameIdea(other, copy)) === index);
}

/**
 * The draft to start from: one kept in the browser while the facilitator holds one of the texts it was based on,
 * otherwise the facilitator's copy.
 */
function restoreDraft(project: Project): IdeaDraftState {
  const serverCopy = { name: project.name, description: project.description };
  const stored = ideaDraftStore.read(project.id);
  if (stored?.bases.some((base) => sameIdea(base, serverCopy))) {
    return { draft: stored.draft, version: 1, savedVersion: 0, serverCopy, sentSaves: [] };
  }
  return { draft: serverCopy, version: 0, savedVersion: 0, serverCopy, sentSaves: [] };
}

function sameIdea(first: IdeaDraft, second: IdeaDraft): boolean {
  return first.name === second.name && first.description === second.description;
}
