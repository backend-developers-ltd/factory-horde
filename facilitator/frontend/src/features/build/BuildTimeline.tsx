import { useId } from "react";
import type { Build, Timestamp } from "../../api/types";
import { buildPhase, isBuildActive } from "../../domain/build";
import { formatClockTime, formatMinutes, minutesBetween } from "../../domain/time";
import { classNames } from "../../ui/classNames";
import { CheckIcon, CrossIcon } from "../../ui/icons";

/** `unknown` marks the latest report while the factory is silent: it may be in progress or done. */
type ItemState = "done" | "current" | "unknown" | "failed";

interface TimelineEnding {
  label: string;
  time: Timestamp | null;
  state: ItemState;
}

/** The factory's progress reports, if it sends any, in the order they arrived, closed by how the build ended. */
export function BuildTimeline({ build }: { build: Build }) {
  const titleId = useId();
  const latestState = latestReportState(build);
  const ending = timelineEnding(build);
  const duration =
    build.status === "completed" && build.finished_at
      ? formatMinutes(minutesBetween(build.created_at, build.finished_at))
      : null;
  const lastIndex = build.progress.length - 1;

  return (
    <section className="card timeline" aria-labelledby={titleId}>
      <div className="timeline__header">
        <h2 id={titleId} className="card__title">
          Build timeline
        </h2>
        {duration && <p className="muted">{duration}</p>}
      </div>
      {build.progress.length === 0 && ending === null ? (
        <p className="timeline__empty muted">Any progress the factory reports appears here.</p>
      ) : (
        <ol className="timeline__list" aria-live="polite">
          {build.progress.map((entry, index) => (
            <TimelineItem
              key={`${entry.time}-${String(index)}`}
              text={entry.text}
              time={entry.time}
              state={index === lastIndex ? latestState : "done"}
            />
          ))}
          {ending && <TimelineItem text={ending.label} time={ending.time} state={ending.state} final />}
        </ol>
      )}
    </section>
  );
}

interface TimelineItemProps {
  text: string;
  time: Timestamp | null;
  state: ItemState;
  final?: boolean;
}

function TimelineItem({ text, time, state, final = false }: TimelineItemProps) {
  return (
    <li className={classNames("timeline__item", `timeline__item--${state}`, final && "timeline__item--final")}>
      <span className="timeline__marker" aria-hidden="true">
        {state === "done" && <CheckIcon className="timeline__glyph" />}
        {state === "failed" && <CrossIcon className="timeline__glyph" />}
      </span>
      <span className="timeline__text">
        {text}
        {state === "current" && <span className="visually-hidden"> (in progress)</span>}
      </span>
      {time && (
        <time className="timeline__time mono" dateTime={time}>
          {formatClockTime(time)}
        </time>
      )}
    </li>
  );
}

function latestReportState(build: Build): ItemState {
  if (buildPhase(build) === "unknown") {
    return "unknown";
  }
  return isBuildActive(build) ? "current" : "done";
}

function timelineEnding(build: Build): TimelineEnding | null {
  switch (build.status) {
    case "completed":
      return { label: "Done", time: build.finished_at, state: "done" };
    case "failed":
      return { label: "Failed", time: build.finished_at, state: "failed" };
    case "cancelled":
      return { label: "Cancelled", time: build.finished_at, state: "failed" };
    default:
      return null;
  }
}
