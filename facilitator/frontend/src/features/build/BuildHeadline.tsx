import type { ReactNode } from "react";
import type { Build, Timestamp } from "../../api/types";
import type { BuildPhase } from "../../domain/build";
import { formatClockTime, formatMinutes, minutesBetween } from "../../domain/time";
import type { VersionHistory } from "../../domain/versions";
import { StepHeading } from "../../ui/StepHeading";

interface BuildHeadlineProps {
  build: Build;
  phase: BuildPhase;
  appTypeLabel: string;
  /** The owner's versions, when the project has any; the headline of a change then speaks of them. */
  history?: VersionHistory | null;
}

/** The page title, which says what state the build is in; changes are announced to screen readers. */
export function BuildHeadline({ build, phase, appTypeLabel, history = null }: BuildHeadlineProps) {
  const { title, subtitle } =
    history !== null && build.change_request !== null && phase !== "unknown"
      ? changeHeadline(build, phase, appTypeLabel, history)
      : headline(build, phase, appTypeLabel);
  return (
    <div aria-live="polite" aria-atomic="true">
      <StepHeading title={title} subtitle={subtitle} />
    </div>
  );
}

interface Headline {
  title: string;
  subtitle: ReactNode;
}

function headline(build: Build, phase: BuildPhase, appTypeLabel: string): Headline {
  const about = aboutBuild(build, appTypeLabel);
  switch (phase) {
    case "starting":
      return { title: "Starting the build…", subtitle: "Checking with the factory that it has your plan." };
    case "waiting":
      return { title: "Waiting for the factory", subtitle: `${about} · The build starts as soon as the factory is free.` };
    case "running":
      return { title: "Your app is being built", subtitle: runningSubtitle(about, build.deadline) };
    case "finishing":
      return { title: "Almost ready", subtitle: `${about} · The factory has finished. Collecting the files…` };
    case "completed":
      return {
        title: "Your app is ready",
        subtitle: build.finished_at
          ? `${about} · built in ${formatMinutes(minutesBetween(build.created_at, build.finished_at))}`
          : about,
      };
    case "failed":
      return { title: "The build failed", subtitle: about };
    case "cancelled":
      return { title: "The build was cancelled", subtitle: about };
    case "unknown":
      return {
        title: "The build’s state is unknown right now",
        subtitle: "The factory hasn’t reported for a while. The build may still be running; this page keeps checking.",
      };
  }
}

/** The headline of a build that changes an earlier version. */
function changeHeadline(build: Build, phase: BuildPhase, appTypeLabel: string, history: VersionHistory): Headline {
  const about = aboutBuild(build, appTypeLabel);
  const coming = `version ${String(history.next)}`;
  const stillCurrent = `${about} · your ${history.noun} is still version ${String(history.current.number)}`;
  switch (phase) {
    case "starting":
      return {
        title: "Your change is being made",
        subtitle: `${about} · Checking with the factory that it has your change for ${coming}.`,
      };
    case "waiting":
      return {
        title: "Your change is being made",
        subtitle: `${about} · Work on ${coming} starts as soon as the factory is free.`,
      };
    case "running":
      return {
        title: "Your change is being made",
        subtitle: runningSubtitle(about, build.deadline, `The factory is working on ${coming}.`),
      };
    case "finishing":
      return {
        title: "Your change is being made",
        subtitle: `${about} · The factory has finished ${coming}. Collecting the files…`,
      };
    case "completed":
      return {
        title: `Version ${String(build.version ?? history.current.number)} is ready`,
        subtitle: build.finished_at
          ? `${about} · changed in ${formatMinutes(minutesBetween(build.created_at, build.finished_at))}`
          : about,
      };
    case "failed":
      return { title: "The change failed", subtitle: stillCurrent };
    case "cancelled":
      return { title: "The change was cancelled", subtitle: stillCurrent };
    case "unknown":
      return headline(build, phase, appTypeLabel);
  }
}

function aboutBuild(build: Build, appTypeLabel: string): string {
  return `${build.project_name} · ${appTypeLabel.toLowerCase()}`;
}

function runningSubtitle(about: string, deadline: Timestamp | null, doing = "The factory is working on your plan."): ReactNode {
  const working = `${about} · ${doing}`;
  if (deadline === null) {
    return working;
  }
  return (
    <>
      {working} It has until <time dateTime={deadline}>{formatClockTime(deadline)}</time> to finish.
    </>
  );
}
