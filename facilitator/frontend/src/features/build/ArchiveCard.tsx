import type { BuildArchive } from "../../api/types";
import { formatFileSize } from "../../domain/fileSize";
import { DownloadIcon, FileIcon } from "../../ui/icons";

/** The built application as one ZIP file; it can be downloaded any number of times. */
export function ArchiveCard({ archive }: { archive: BuildArchive }) {
  return (
    <section className="card archive-card" aria-label="Your app">
      <span className="archive-card__icon" aria-hidden="true">
        <FileIcon className="archive-card__icon-glyph" />
      </span>
      <div className="archive-card__info">
        <p className="archive-card__name mono">{archive.filename}</p>
        <p className="muted">{formatFileSize(archive.size_bytes)} · ZIP archive</p>
      </div>
      <a
        className="button button--primary archive-card__download"
        href={archive.download_url}
        download
        aria-label={`Download ${archive.filename}`}
      >
        Download
        <DownloadIcon className="button__icon" />
      </a>
    </section>
  );
}
