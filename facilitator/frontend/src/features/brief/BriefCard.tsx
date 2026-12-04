import { useId, useState } from "react";
import { BRIEF_SECTIONS, filledSectionCount } from "../../domain/brief";
import { classNames } from "../../ui/classNames";
import { ChevronDownIcon } from "../../ui/icons";
import { BriefSections, type BriefProps } from "./BriefSections";
import "./Brief.css";

/** The brief beside the wizard steps on wider screens. */
export function BriefCard(props: BriefProps) {
  const titleId = useId();
  return (
    <section className="card brief" aria-labelledby={titleId}>
      <div className="brief__header">
        <h2 id={titleId} className="brief__title">
          Your brief
        </h2>
        <p className="muted">Fills in as you go</p>
      </div>
      <BriefSections {...props} />
    </section>
  );
}

/** The brief folded into a bar under the step progress on phones; it opens in place. */
export function BriefBar(props: BriefProps) {
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  return (
    <section className="card brief brief--bar">
      <h2 className="brief__bar-heading">
        <button
          type="button"
          className="brief__toggle"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => {
            setOpen(!open);
          }}
        >
          <span className="brief__title">Your brief</span>{" "}
          <span className="brief__count muted">
            {filledSectionCount(props.project)} of {BRIEF_SECTIONS.length} filled
          </span>
          <ChevronDownIcon className={classNames("brief__chevron", open && "brief__chevron--open")} />
        </button>
      </h2>
      <div id={bodyId} className="brief__panel" hidden={!open}>
        <BriefSections {...props} />
      </div>
    </section>
  );
}
