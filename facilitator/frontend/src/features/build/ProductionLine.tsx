import { classNames } from "../../ui/classNames";
import { FactoryMark } from "../../ui/FactoryMark";

interface ProductionLineProps {
  /** Smoke rises and crates leave on the belt; otherwise the factory stands still by an empty belt. */
  working: boolean;
}

/** A decorative pixel factory on a conveyor belt, shown while a build is active. */
export function ProductionLine({ working }: ProductionLineProps) {
  return (
    <div className={classNames("production-line", working && "production-line--working")} aria-hidden="true">
      <span className="production-line__smoke" />
      <span className="production-line__smoke" />
      <span className="production-line__smoke" />
      <FactoryMark className="production-line__factory" />
      <span className="production-line__belt" />
    </div>
  );
}
