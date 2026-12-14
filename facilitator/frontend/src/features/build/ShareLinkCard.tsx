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
  /** The owner's private link, shown first; the shared page has none and shows only the link to itself. */
  privateToken?: PrivateToken | null;
}

/**
 * Warns that there are no accounts and copies the links that lead back: for the owner the private link to the
 * project and the share link of the build, on the shared page the link to that page.
 */
export function ShareLinkCard({ shareToken, hasDownload, privateToken = null }: ShareLinkCardProps) {
  const titleId = useId();
  const shareLink = shareLinkUrl(shareToken);

  return (
    <section className="notice notice--accent share-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="share-card__title">
        <BookmarkIcon className="share-card__icon" />
        Save it now
      </h2>
      {privateToken === null ? (
        <div className="share-card__body">
          <LinkField
            label="Link to this page"
            link={shareLink}
            text={
              hasDownload
                ? "There are no accounts yet. Download the file and keep the link to this page. It is the only way back to your app."
                : "There are no accounts yet. Keep the link to this page. It is the only way back to your build."
            }
          />
        </div>
      ) : (
        <div className="share-card__body share-card__body--links">
          <LinkField
            name="Private link · your way back"
            label="Private link"
            link={privateLinkUrl(privateToken)}
            text={
              hasDownload
                ? "There are no accounts yet. This link is the only way back to your project from another browser. Keep it to yourself: whoever has it can read your conversation, open the site and ask for changes."
                : "There are no accounts yet. This link is the only way back to your project from another browser. Keep it to yourself: whoever has it can read your conversation and follow the build."
            }
          />
          <LinkField
            name="Share link · to show others"
            label="Share link"
            link={shareLink}
            text={
              hasDownload
                ? "Shows this version’s page and its ZIP file. It cannot open the site or change anything."
                : "Shows this build’s page, and its ZIP file once it’s ready. It cannot open the site or change anything."
            }
          />
        </div>
      )}
    </section>
  );
}

interface LinkFieldProps {
  /** The heading of one of several links; a single link has none. */
  name?: string;
  /** The field's label for screen readers. */
  label: string;
  link: string;
  text: string;
}

/** A link in a read-only field, what it is for and a button that copies it. */
function LinkField({ name, label, link, text }: LinkFieldProps) {
  const nameId = useId();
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

  const field = (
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

  if (name === undefined) {
    return field;
  }
  return (
    <div className="share-card__row" role="group" aria-labelledby={nameId}>
      <p id={nameId} className="share-card__name">
        {name}
      </p>
      {field}
    </div>
  );
}
