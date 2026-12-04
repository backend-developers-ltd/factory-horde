import type { ReactNode } from "react";
import { describeError } from "../api/errorMessages";

export function PageLoading() {
  return (
    <div className="page-status" role="status">
      <p className="muted">Loading…</p>
    </div>
  );
}

interface PageMessageProps {
  title: string;
  children: ReactNode;
}

/** A page-wide message shown instead of the content, for example when it could not be loaded. */
export function PageMessage({ title, children }: PageMessageProps) {
  return (
    <div className="page-status">
      <div className="page-status__body">
        <h1 className="page-status__title">{title}</h1>
        {children}
      </div>
    </div>
  );
}

interface PageLoadFailureProps {
  error: unknown;
  onRetry: () => void;
}

export function PageLoadFailure({ error, onRetry }: PageLoadFailureProps) {
  return (
    <PageMessage title="This page didn't load">
      <p className="notice notice--error" role="alert">
        {describeError(error)}
      </p>
      <button type="button" className="button button--outline" onClick={onRetry}>
        Try again
      </button>
    </PageMessage>
  );
}
