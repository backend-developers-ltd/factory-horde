import { useId } from "react";
import type { ProjectVersion } from "../../api/types";
import { formatDateTime } from "../../domain/time";

/** Every version of the project, newest first, each still to open and download. */
export function VersionsCard({ versions }: { versions: readonly ProjectVersion[] }) {
  const titleId = useId();
  return (
    <section className="card run-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="card__title">
        Versions
      </h2>
      <ol className="versions-card__list">
        {versions.map((version) => (
          <li key={version.number} className="version-row">
            <span className="version-row__name">
              Version {version.number}
              {version.current && <span className="pill">current</span>}
            </span>
            <span>
              {version.change_request ?? "First build"}
              {version.finished_at && <span className="muted"> · {formatDateTime(version.finished_at)}</span>}
            </span>
            <span className="version-row__actions">
              {version.site_url !== null && (
                <a
                  className="link-button"
                  href={version.site_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  aria-label={`Open version ${version.number}`}
                >
                  Open
                </a>
              )}
              {version.archive !== null && (
                <a
                  className="link-button"
                  href={version.archive.download_url}
                  download
                  aria-label={`Download the ZIP of version ${version.number}`}
                >
                  ZIP
                </a>
              )}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
