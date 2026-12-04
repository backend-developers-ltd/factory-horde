import type { Build, BuildStatus } from "../api/types";

/** What the customer is told about a build: its status, or `unknown` when the factory has gone quiet. */
export type BuildPhase = BuildStatus | "unknown";

const ACTIVE_STATUSES: ReadonlySet<BuildStatus> = new Set(["starting", "waiting", "running", "finishing"]);

/** True while the build may still change on its own. */
export function isBuildActive(build: Build): boolean {
  return ACTIVE_STATUSES.has(build.status);
}

export function buildPhase(build: Build): BuildPhase {
  return isBuildActive(build) && !build.status_known ? "unknown" : build.status;
}

/** True when the build ended without a result, so the customer may order the plan again. */
export function buildStopped(build: Build): boolean {
  return build.status === "failed" || build.status === "cancelled";
}
