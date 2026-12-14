import type { BuildArchive } from "../../api/types";
import { formatFileSize } from "../../domain/fileSize";
import { DownloadIcon, ExternalLinkIcon, FileIcon, GlobeIcon } from "../../ui/icons";

/** The built application as one ZIP file, after the website to open when the owner has one. */
export function ArchiveCard({ archive, siteUrl = null }: { archive: BuildArchive; siteUrl?: string | null }) {
  const zip = (
    <section className="card archive-card" aria-label="Your app">
      <span className="archive-card__icon" aria-hidden="true">
        <FileIcon className="archive-card__icon-glyph" />
      </span>
      <div className="archive-card__info">
        <p className="archive-card__name mono">{archive.filename}</p>
        <p className="muted">{formatFileSize(archive.size_bytes)} · ZIP archive</p>
      </div>
      <a
        className={`button ${siteUrl === null ? "button--primary" : "button--outline"} archive-card__download`}
        href={archive.download_url}
        download
        aria-label={`Download ${archive.filename}`}
      >
        Download
        <DownloadIcon className="button__icon" />
      </a>
    </section>
  );
  if (siteUrl === null) {
    return zip;
  }
  return (
    <>
      <section className="card archive-card" aria-label="Your website">
        <span className="archive-card__icon" aria-hidden="true">
          <GlobeIcon className="archive-card__icon-glyph" />
        </span>
        <div className="archive-card__info">
          <p className="archive-card__name">Your website</p>
          <p className="muted">Opens in a new tab. The address works for an hour; open it again from here any time.</p>
        </div>
        <a className="button button--primary archive-card__open" href={siteUrl} target="_blank" rel="noopener noreferrer">
          Open your website
          <ExternalLinkIcon className="button__icon" />
        </a>
      </section>
      {zip}
    </>
  );
}
