import type { Build, Project, ProjectVersion } from "../api/types";
import { buildStopped, isBuildActive } from "./build";

/** The finished versions of the owner's project. */
export interface VersionHistory {
  /** Newest first. */
  versions: readonly ProjectVersion[];
  /** The version a change starts from, and the one the owner's site is until a change succeeds. */
  current: ProjectVersion;
  /** The number the next version gets. */
  next: number;
  /** What the owner got: a website to open, or only an app to download. */
  noun: "site" | "app";
}

/** Where the latest build stands: a finished version, a change under way, or a change that ended without one. */
export type LatestBuildState = "version" | "changing" | "not_made";

/** The project's versions; null until the first build's files are stored. */
export function versionHistory(project: Project): VersionHistory | null {
  const current = project.versions.find((version) => version.current);
  const newest = project.versions[0];
  if (current === undefined || newest === undefined) {
    return null;
  }
  return {
    versions: project.versions,
    current,
    next: newest.number + 1,
    noun: current.site_url === null ? "app" : "site",
  };
}

export function latestBuildState(build: Build): LatestBuildState {
  if (isBuildActive(build)) {
    return "changing";
  }
  return buildStopped(build) ? "not_made" : "version";
}

/**
 * The build's place among the versions, for its facts: null for the first build of a project with one version,
 * which reads as it did before there were versions.
 */
export function versionFact(build: Build, history: VersionHistory): string | null {
  if (build.change_request === null && history.versions.length <= 1) {
    return null;
  }
  switch (latestBuildState(build)) {
    case "version":
      return `${String(build.version ?? history.current.number)} of ${String(history.versions.length)}`;
    case "changing":
      return `${String(history.next)}, in progress`;
    case "not_made":
      return `${String(history.next)}, not made`;
  }
}
