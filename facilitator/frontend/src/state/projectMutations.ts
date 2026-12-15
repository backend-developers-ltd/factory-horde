import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { RefObject } from "react";
import { ApiError, type RequestOptions } from "../api/client";
import { facilitatorApi } from "../api/facilitatorApi";
import type { Project, ProjectChanges } from "../api/types";
import { chatDraftStore } from "./chatDraftStore";
import { ideaDraftStore } from "./ideaDraftStore";
import { queryKeys } from "./queries";

/** Changes to the project run one at a time, in the order they were made. */
const PROJECT_SCOPE = { id: "project" };

const CONFLICT = 409;

const startOverKey = (projectId: string) => ["start-over", projectId];

/** Project fields as one of the user's edits left them, in a form that is saved while the user types. */
export interface ProjectEdit<Changes extends ProjectChanges = ProjectChanges> {
  changes: Changes;
  /** Counts the edits made so far, so a save can report which of them the facilitator holds. */
  version: number;
}

/** A request that saves an edit; every request is its own object, also when two of them save the same edit. */
export interface SaveRequest<Edit extends ProjectEdit> {
  readonly edit: Edit;
}

/** What became of a save request: the facilitator applied or rejected it, or it failed without an answer. */
export type SaveOutcome = "applied" | "rejected" | "unknown";

/** Learns about every save request when it is sent and when it ends. */
export interface SaveRequestListener<Edit extends ProjectEdit> {
  sent: (request: SaveRequest<Edit>) => void;
  ended: (request: SaveRequest<Edit>, outcome: SaveOutcome) => void;
}

function useProjectMutation<Variables = void>(mutationFn: (variables: Variables) => Promise<Project | null>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    scope: PROJECT_SCOPE,
    // A poll answered after the change would show the project as it was before it.
    onMutate: () => queryClient.cancelQueries({ queryKey: queryKeys.project }),
    onSuccess: (project) => {
      queryClient.setQueryData(queryKeys.project, project);
    },
    onError: async (error) => {
      if (error instanceof ApiError && error.status === CONFLICT) {
        await queryClient.invalidateQueries({ queryKey: queryKeys.project });
      }
    },
  });
}

export const useUpdateProject = () =>
  useProjectMutation((changes: ProjectChanges) => facilitatorApi.updateProject(changes));

/**
 * Saves `latestEdit` as it is when the save runs, which may be after later edits.
 *
 * Skipped once the session's project is no longer `projectId`, as after Start over: the save would otherwise create a
 * new project from the discarded text.
 */
export function useSaveLatestEdit<Edit extends ProjectEdit>(
  projectId: string,
  latestEdit: RefObject<Edit>,
  listener: SaveRequestListener<Edit>,
) {
  const queryClient = useQueryClient();
  return useProjectMutation(async () => {
    const current = queryClient.getQueryData<Project | null>(queryKeys.project) ?? null;
    return current?.id === projectId ? saveEdit(latestEdit.current, listener) : current;
  });
}

/**
 * Returns a function that saves an edit while the page is hidden or closed: the request starts at once instead of
 * waiting for earlier project changes, and the browser completes it even if the page unloads.
 *
 * Nothing is sent while a Start over of `projectId` runs: arriving after the discard, the save would create a new
 * project from the discarded text.
 */
export function useSaveBeforeLeaving<Edit extends ProjectEdit>(
  projectId: string,
  listener: SaveRequestListener<Edit>,
): (edit: Edit) => void {
  const queryClient = useQueryClient();
  const { mutate } = useMutation({
    mutationFn: (edit: Edit) => saveEdit(edit, listener, { keepalive: true }),
    onSuccess: (project) => {
      queryClient.setQueryData(queryKeys.project, project);
    },
  });
  return (edit) => {
    if (queryClient.isMutating({ mutationKey: startOverKey(projectId) }) === 0) {
      mutate(edit);
    }
  };
}

async function saveEdit<Edit extends ProjectEdit>(
  edit: Edit,
  listener: SaveRequestListener<Edit>,
  options?: RequestOptions,
) {
  const request: SaveRequest<Edit> = { edit };
  listener.sent(request);
  try {
    const project = await facilitatorApi.updateProject(edit.changes, options);
    listener.ended(request, "applied");
    return project;
  } catch (error) {
    listener.ended(request, error instanceof ApiError ? "rejected" : "unknown");
    throw error;
  }
}

export const useOpenInterview = () => useProjectMutation(facilitatorApi.openInterview);

export const useSendMessage = () => useProjectMutation(facilitatorApi.sendMessage);

export const useFinishInterview = () => useProjectMutation(facilitatorApi.finishInterview);

export const useRetryInterview = () => useProjectMutation(facilitatorApi.retryInterview);

export const useStartBuild = () => useProjectMutation(facilitatorApi.startBuild);

export const useRequestChange = () => useProjectMutation(facilitatorApi.requestChange);

/** Discards the session's project; the wizard then starts again as a blank draft. */
export function useStartOver(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: startOverKey(projectId),
    mutationFn: facilitatorApi.startOver,
    scope: PROJECT_SCOPE,
    onMutate: () => queryClient.cancelQueries({ queryKey: queryKeys.project }),
    onSuccess: () => {
      chatDraftStore.write(projectId, "");
      ideaDraftStore.clear(projectId);
      queryClient.setQueryData(queryKeys.project, null);
    },
  });
}
