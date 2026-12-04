import type { ReactNode } from "react";
import "./PageShell.css";

interface PageShellProps {
  header: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
}

export function PageShell({ header, footer, children }: PageShellProps) {
  return (
    <div className="page">
      {header}
      <main className="page__main">{children}</main>
      {footer}
    </div>
  );
}
