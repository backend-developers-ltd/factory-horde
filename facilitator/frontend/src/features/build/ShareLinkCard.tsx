import { useEffect, useId, useState } from "react";
import type { PrivateToken, ShareToken } from "../../api/types";
import { privateLinkUrl, shareLinkUrl } from "../../domain/shareLink";
import { BookmarkIcon, CopyIcon } from "../../ui/icons";

/** How long "Copied" replaces the button label. */
const COPIED_FEEDBACK_MS = 2_500;

type CopyState = "idle" | "copied" | "failed";

interface ShareLinkCardProps {
  shareToken: ShareToken;
  /** True once there is a file to download, which the advice then mentions. */
  hasDownload: boolean;
  /** The owner's private link, shown first; the shared page has none. */
  privateToken?: PrivateToken | null;
}

/** Warns that there are no accounts, so the links are the only way back, and copies them. */
export function ShareLinkCard({ shareToken, hasDownload, privateToken = null }: ShareLinkCardProps) {
  const titleId = useId();
  return (
    <section className="notice notice--accent share-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="share-card__title">
        <BookmarkIcon className="share-card__icon" />
        Save it now
      </h2>
      <div className="share-card__body">
        {privateToken === null ? (
          <LinkField
            label="Link to this page"
            link={shareLinkUrl(shareToken)}
            text={
              hasDownload
                ? "There are no accounts yet. Download the file and keep the link to this page. It is the only way back to your app."
                : "There are no accounts yet. Keep the link to this page. It is the only way back to your build."
            }
          />
        ) : (
          <>
            <LinkField
              label="Private link"
              link={privateLinkUrl(privateToken)}
              text="There are no accounts yet. Your private link is the only way back to your project from another browser. Keep it to yourself: whoever has it can read your conversation and ask for changes."
            />
            <LinkField
              label="Share link"
              link={shareLinkUrl(shareToken)}
              text="The share link shows this build’s page to others, with its ZIP file once it is ready. It cannot change anything."
            />
          </>
        )}
      </div>
    </section>
  );
}

function LinkField({ label, link, text }: { label: string; link: string; text: string }) {
  const inputId = useId();
  const [copyState, setCopyState] = useState<CopyState>("idle");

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
    <>
      <p>{text}</p>
      <div className="share-card__link">
        <label className="visually-hidden" htmlFor={inputId}>
          {label}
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
    </>
  );
}
