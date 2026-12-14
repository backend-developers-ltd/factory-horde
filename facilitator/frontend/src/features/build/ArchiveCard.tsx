import type { BuildArchive } from "../../api/types";
import { formatFileSize } from "../../domain/fileSize";
import { classNames } from "../../ui/classNames";
import { DownloadIcon, ExternalLinkIcon, FileIcon, GlobeIcon } from "../../ui/icons";

interface ArchiveCardProps {
  archive: BuildArchive;
  /** Where the owner opens the built website; null when there is none to open, as on the shared page. */
  siteUrl: string | null;
  /** The version the files are, named on the website's row; leave it out for a project's only version. */
  version?: number;
  /** A line above the rows, such as which version stays while a change is made. */
  note?: string;
}

/**
 * The built application as one ZIP file; it can be downloaded any number of times. A website the owner can
 * open comes first, and the download becomes the second choice.
 */
export function ArchiveCard({ archive, siteUrl, version, note }: ArchiveCardProps) {
  const lead = note ? <p className="archive-card__note label">{note}</p> : null;
  if (siteUrl === null && lead) {
    return (
      <section className="card archive-card archive-card--rows" aria-label="Your app">
        {lead}
        <div className="archive-card__row">
          <ArchiveFile archive={archive} primary />
        </div>
      </section>
    );
  }
  if (siteUrl === null) {
    return (
      <section className="card archive-card" aria-label="Your app">
        <ArchiveFile archive={archive} primary />
      </section>
    );
  }
  return (
    <section className="card archive-card archive-card--site" aria-label="Your website">
      {lead}
      <div className="archive-card__row">
        <span className="archive-card__icon" aria-hidden="true">
          <GlobeIcon className="archive-card__icon-glyph" />
        </span>
        <div className="archive-card__info">
          <p className="archive-card__name">
            {version === undefined ? "Your website" : `Your website · version ${String(version)}`}
          </p>
          <p className="muted">Opens in a new tab. The address works for an hour; open it again from here any time.</p>
        </div>
        <a
          className="button button--primary archive-card__open"
          href={siteUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          Open your website
          <ExternalLinkIcon className="button__icon" />
        </a>
      </div>
      <div className="archive-card__row">
        <ArchiveFile archive={archive} primary={false} />
      </div>
    </section>
  );
}

function ArchiveFile({ archive, primary }: { archive: BuildArchive; primary: boolean }) {
  return (
    <>
      <span className="archive-card__icon" aria-hidden="true">
        <FileIcon className="archive-card__icon-glyph" />
      </span>
      <div className="archive-card__info">
        <p className="archive-card__name mono">{archive.filename}</p>
        <p className="muted">{formatFileSize(archive.size_bytes)} · ZIP archive</p>
      </div>
      <a
        className={classNames("button", primary ? "button--primary" : "button--outline", "archive-card__download")}
        href={archive.download_url}
        download
        aria-label={`Download ${archive.filename}`}
      >
        Download
        <DownloadIcon className="button__icon" />
      </a>
    </>
  );
}
