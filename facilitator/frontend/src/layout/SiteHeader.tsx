import type { ReactNode } from "react";
import { Link } from "react-router";
import { FactoryMark } from "../ui/FactoryMark";
import "./SiteHeader.css";

/** The page header with the FactoryHorde logo; `children` are placed on the right. */
export function SiteHeader({ children }: { children?: ReactNode }) {
  return (
    <header className="site-header">
      <div className="site-header__inner">
        <Link to="/" className="site-header__brand">
          <FactoryMark className="site-header__mark" />
          <span className="site-header__wordmark">FactoryHorde</span>
        </Link>
        {children && <div className="site-header__actions">{children}</div>}
      </div>
    </header>
  );
}
