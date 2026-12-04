import { useQuery } from "@tanstack/react-query";
import { facilitatorApi } from "../api/facilitatorApi";
import type { ShareToken } from "../api/types";
import { buildPollInterval, projectPollInterval } from "./polling";

export const queryKeys = {
  catalog: ["catalog"],
  project: ["project"],
  build: (shareToken: ShareToken) => ["build", shareToken],
} as const;

/** The catalog changes only with a deployment, so it is fetched once per page load. */
export function useCatalog() {
  return useQuery({
    queryKey: queryKeys.catalog,
    queryFn: facilitatorApi.getCatalog,
    staleTime: Infinity,
  });
}

/** The session's project, or null before the first change creates it. */
export function useProject() {
  return useQuery({
    queryKey: queryKeys.project,
    queryFn: facilitatorApi.getProject,
    refetchInterval: (query) => projectPollInterval(query.state.data),
    refetchIntervalInBackground: false,
  });
}

export function useSharedBuild(shareToken: ShareToken) {
  return useQuery({
    queryKey: queryKeys.build(shareToken),
    queryFn: () => facilitatorApi.getBuild(shareToken),
    refetchInterval: (query) => buildPollInterval(query.state.data),
    refetchIntervalInBackground: false,
  });
}
