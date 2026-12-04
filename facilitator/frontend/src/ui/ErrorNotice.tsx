import type { ReactNode } from "react";
import { describeError } from "../api/errorMessages";

interface ErrorNoticeProps {
  /** A failed request; nothing is shown while it is null. */
  error: unknown;
  children?: ReactNode;
}

/** Explains a failed request to the user; `children` can offer a way to recover, such as a retry button. */
export function ErrorNotice({ error, children }: ErrorNoticeProps) {
  if (error === null || error === undefined) {
    return null;
  }
  return (
    <div className="notice notice--error error-notice" role="alert">
      <p>{describeError(error)}</p>
      {children}
    </div>
  );
}
