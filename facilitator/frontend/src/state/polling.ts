import type { Build, Project } from "../api/types";
import { isBuildActive } from "../domain/build";

/** How often to ask for the factory's interview reply while it is pending. */
export const INTERVIEW_POLL_MS = 2_000;

/** How often to refresh the subnet dashboard; validators report a round about once an hour. */
export const SCORES_POLL_MS = 60_000;

/** How often to refresh a build that may still change. */
export const BUILD_POLL_MS = 5_000;

/** How often to read which factories the chain offers; the facilitator itself reads the chain every 2 minutes. */
export const CHAIN_POLL_MS = 60_000;

export function buildPollInterval(build: Build | null | undefined): number | false {
  if (!build) {
    return false;
  }
  return isBuildActive(build) || !build.status_known ? BUILD_POLL_MS : false;
}

export function projectPollInterval(project: Project | null | undefined): number | false {
  if (!project) {
    return false;
  }
  if (project.interview.status === "awaiting_reply") {
    return INTERVIEW_POLL_MS;
  }
  return buildPollInterval(project.build);
}
