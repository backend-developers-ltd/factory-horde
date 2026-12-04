import { useEffect, useId, useState } from "react";
import type { ShareToken } from "../../api/types";
import { shareLinkUrl } from "../../domain/shareLink";
import { BookmarkIcon, CopyIcon } from "../../ui/icons";

/** How long "Copied" replaces the button label. */
const COPIED_FEEDBACK_MS = 2_500;

type CopyState = "idle" | "copied" | "failed";

interface ShareLinkCardProps {
  shareToken: ShareToken;
  /** True once there is a file to download, which the advice then mentions. */
  hasDownload: boolean;
}

/** Warns that the link to this page is the only way back to the build, and copies it. */
export function ShareLinkCard({ shareToken, hasDownload }: ShareLinkCardProps) {
  const titleId = useId();
  const inputId = useId();
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const link = shareLinkUrl(shareToken);

  useEffect(() => {
    if (copyState !== "copied") {
      return;
    }
    const timer = window.setTimeout(() => {
      setCopyState("idle");
    }, COPIED_FEEDBACK_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [copyState]);

  const copy = () => {
    navigator.clipboard.writeText(link).then(
      () => {
        setCopyState("copied");
      },
      () => {
        setCopyState("failed");
      },
    );
  };

  return (
    <section className="notice notice--accent share-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="share-card__title">
        <BookmarkIcon className="share-card__icon" />
        Save it now
      </h2>
      <div className="share-card__body">
        <p>
          {hasDownload
            ? "There are no accounts yet. Download the file and keep the link to this page. It is the only way back to your app."
            : "There are no accounts yet. Keep the link to this page. It is the only way back to your build."}
        </p>
        <div className="share-card__link">
          <label className="visually-hidden" htmlFor={inputId}>
            Link to this page
          </label>
          <input
            id={inputId}
            className="field__input share-card__input mono"
            type="text"
            readOnly
            value={link}
            onFocus={(event) => {
              event.target.select();
            }}
          />
          <button type="button" className="button button--outline share-card__copy" onClick={copy}>
            <CopyIcon className="button__icon" />
            {copyState === "copied" ? "Copied" : "Copy link"}
          </button>
        </div>
        <p className="visually-hidden" role="status">
          {copyState === "copied" ? "The link is copied." : ""}
        </p>
        {copyState === "failed" && (
          <p className="field__error" role="alert">
            Copying didn’t work. Select the link and copy it yourself.
          </p>
        )}
      </div>
    </section>
  );
}
