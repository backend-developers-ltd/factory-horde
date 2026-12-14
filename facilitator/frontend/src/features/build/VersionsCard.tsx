import { useId, type ReactNode } from "react";
import type { Build } from "../../api/types";
import { formatDateTime } from "../../domain/time";
import { latestBuildState, type VersionHistory } from "../../domain/versions";
import { classNames } from "../../ui/classNames";

interface VersionsCardProps {
  /** The latest build, listed first while it is a change that is under way or ended without a version. */
  build: Build;
  history: VersionHistory;
}

/** Every version of the project, newest first, each still to open and download; shown once there are two rows. */
export function VersionsCard({ build, history }: VersionsCardProps) {
  const titleId = useId();
  const attempt = attemptRow(build, history);
  const rowCount = history.versions.length + (attempt ? 1 : 0);
  if (rowCount < 2) {
    return null;
  }
  return (
    <section className="card versions-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="card__title">
        Versions
      </h2>
      <ol className="versions-card__list">
        {attempt}
        {history.versions.map((version) => (
          <VersionRow
            key={version.number}
            name={`Version ${String(version.number)}`}
            pill={version.current ? "current" : null}
            what={version.change_request ?? "First build"}
            meta={version.finished_at && formatDateTime(version.finished_at)}
          >
            {version.site_url !== null && (
              <a
                className="link-button"
                href={version.site_url}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={`Open version ${String(version.number)}`}
              >
                Open
              </a>
            )}
            {version.archive !== null && (
              <a
                className="link-button"
                href={version.archive.download_url}
                download
                aria-label={`Download the ZIP of version ${String(version.number)}`}
              >
                ZIP
              </a>
            )}
          </VersionRow>
        ))}
      </ol>
    </section>
  );
}

/** The latest build when it is not a version: the change being made, or one that ended without a version. */
function attemptRow(build: Build, history: VersionHistory) {
  if (build.change_request === null) {
    return null;
  }
  switch (latestBuildState(build)) {
    case "version":
      return null;
    case "changing":
      return (
        <VersionRow
          name={`Version ${String(history.next)}`}
          pill="in progress"
          quietPill
          what={build.change_request}
          meta={`started ${formatDateTime(build.created_at)}`}
        />
      );
    case "not_made":
      return (
        <VersionRow
          name="Not made"
          what={build.change_request}
          meta={
            build.finished_at &&
            `${build.status === "cancelled" ? "cancelled" : "failed"} ${formatDateTime(build.finished_at)}`
          }
          muted
        />
      );
  }
}

interface VersionRowProps {
  name: string;
  pill?: string | null;
  quietPill?: boolean;
  what: string;
  meta: string | null;
  muted?: boolean;
  /** Links to the version's site and files; none for a version that is not made. */
  children?: ReactNode;
}

function VersionRow({ name, pill = null, quietPill = false, what, meta, muted = false, children }: VersionRowProps) {
  return (
    <li className={classNames("version-row", muted && "version-row--muted")}>
      <span className="version-row__name">
        {name}
        {pill !== null && <span className={classNames("pill", "version-row__pill", quietPill && "pill--quiet")}>{pill}</span>}
      </span>
      <span className="version-row__what">
        {what}
        {meta !== null && <span className="version-row__meta">{meta}</span>}
      </span>
      <span className="version-row__actions">{children}</span>
    </li>
  );
}
