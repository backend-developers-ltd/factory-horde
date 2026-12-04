import type { ReactNode } from "react";
import "./Columns.css";

interface ColumnsProps {
  /** The side column; on phones it follows the main column. */
  aside?: ReactNode;
  children: ReactNode;
}

/** The page body: a main column and an optional side column. */
export function Columns({ aside, children }: ColumnsProps) {
  return (
    <div className="columns">
      <div className="columns__main">{children}</div>
      {aside && <div className="columns__aside">{aside}</div>}
    </div>
  );
}
