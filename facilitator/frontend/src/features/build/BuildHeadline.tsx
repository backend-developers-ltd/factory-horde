import type { ReactNode } from "react";
import type { Build, Timestamp } from "../../api/types";
import { buildStopped, type BuildPhase } from "../../domain/build";
import { formatClockTime, formatMinutes, minutesBetween } from "../../domain/time";
import { StepHeading } from "../../ui/StepHeading";

interface BuildHeadlineProps {
  build: Build;
  phase: BuildPhase;
  appTypeLabel: string;
}

/** The page title, which says what state the build is in; changes are announced to screen readers. */
export function BuildHeadline({ build, phase, appTypeLabel }: BuildHeadlineProps) {
  const { title, subtitle } = headline(build, phase, appTypeLabel);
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
  const about = `${build.project_name} · ${appTypeLabel.toLowerCase()}`;
  if (build.change_request !== null && phase !== "unknown" && phase !== "completed") {
    return buildStopped(build)
      ? { title: "The change was not made", subtitle: about }
      : {
          title: "Your change is being made",
          subtitle: runningSubtitle(about, build.deadline, "The factory is working on your change."),
        };
  }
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
