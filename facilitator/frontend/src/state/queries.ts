import { useQuery } from "@tanstack/react-query";
import { facilitatorApi } from "../api/facilitatorApi";
import type { ShareToken } from "../api/types";
import { servedChain } from "../layout/chain";
import { buildPollInterval, CHAIN_POLL_MS, projectPollInterval, SCORES_POLL_MS } from "./polling";

export const queryKeys = {
  catalog: ["catalog"],
  project: ["project"],
  chain: ["chain"],
  build: (shareToken: ShareToken) => ["build", shareToken],
  scores: ["scores"],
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

/** The factories on the chain the page names; never asked when it names none, as the API then answers 404. */
export function useChain() {
  return useQuery({
    queryKey: queryKeys.chain,
    queryFn: facilitatorApi.getChain,
    enabled: servedChain() !== null,
    refetchInterval: CHAIN_POLL_MS,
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

export function useScores() {
  return useQuery({
    queryKey: queryKeys.scores,
    queryFn: facilitatorApi.getScores,
    refetchInterval: SCORES_POLL_MS,
    refetchIntervalInBackground: false,
  });
}
