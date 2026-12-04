import { classNames } from "./classNames";
import "./FactoryMark.css";

interface FactoryMarkProps {
  /** `inverse` draws the factory in white, for dark backgrounds such as the chat avatar. */
  tone?: "ink" | "inverse";
  className?: string;
}

/** The FactoryHorde pixel factory. */
export function FactoryMark({ tone = "ink", className }: FactoryMarkProps) {
  return (
    <svg
      className={classNames("factory-mark", `factory-mark--${tone}`, className)}
      viewBox="0 0 14 14"
      shapeRendering="crispEdges"
      aria-hidden="true"
      focusable="false"
    >
      <path
        className="factory-mark__frame"
        d="M12 0h2v5h-2zM0 2h1v1h1v1h1v1H0zM4 2h1v1h1v1h1v1H4zM8 2h1v1h1v1h1v1H8zM0 5h14v9H0z"
      />
      <path className="factory-mark__hall" d="M1 7h12v5H1z" />
      <path className="factory-mark__frame" d="M6 11h2v1H6z" />
      <path className="factory-mark__window" d="M2 8h2v2H2zm4 0h2v2H6zm4 0h2v2h-2z" />
    </svg>
  );
}
