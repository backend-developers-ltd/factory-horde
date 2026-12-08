import type { ReactNode } from "react";
import { Link } from "react-router";
import { DASHBOARD_PATH } from "../paths";
import { FactoryMark } from "../ui/FactoryMark";
import { ChainFactories } from "./ChainFactories";
import { CHAIN_LABELS, servedChain } from "./chain";
import "./SiteHeader.css";

/**
 * The page header with the FactoryHorde logo, the served chain and the factory serving it; `children` are placed on
 * the right.
 */
export function SiteHeader({ children }: { children?: ReactNode }) {
  const chain = servedChain();
  return (
    <header className="site-header">
      <div className="site-header__inner">
        <div className="site-header__identity">
          <Link to={DASHBOARD_PATH} className="site-header__brand">
            <FactoryMark className="site-header__mark" />
            <span className="site-header__wordmark">FactoryHorde</span>
          </Link>
          {chain && <span className={`chain-badge chain-badge--${chain}`}>{CHAIN_LABELS[chain]}</span>}
          {chain && <ChainFactories chain={chain} />}
        </div>
        {children && <div className="site-header__actions">{children}</div>}
      </div>
    </header>
  );
}
