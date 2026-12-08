import { useId, useState, type ReactNode } from "react";
import type { Build } from "../../api/types";
import { buildStopped } from "../../domain/build";
import { shortHotkey, shortImage } from "../../domain/factory";
import { Dialog } from "../../ui/Dialog";
import { Markdown } from "../../ui/Markdown";

interface BuildFactsProps {
  build: Build;
  appTypeLabel: string;
  /** A way to read the conversation that led to the plan. */
  conversation?: ReactNode;
}

/** What the build is for, with the plan it builds. */
export function BuildFacts({ build, appTypeLabel, conversation }: BuildFactsProps) {
  const titleId = useId();
  const [planOpen, setPlanOpen] = useState(false);
  return (
    <section className="card build-facts" aria-labelledby={titleId}>
      <h2 id={titleId} className="card__title build-facts__title">
        {factsTitle(build)}
      </h2>
      <dl className="build-facts__list">
        <div className="build-facts__item">
          <dt className="label">Project</dt>
          <dd>{build.project_name}</dd>
        </div>
        <div className="build-facts__item">
          <dt className="label">App type</dt>
          <dd>{appTypeLabel}</dd>
        </div>
        <div className="build-facts__item">
          <dt className="label">Plan</dt>
          <dd>
            <button
              type="button"
              className="link-button build-facts__link"
              onClick={() => {
                setPlanOpen(true);
              }}
            >
              View the plan
            </button>
          </dd>
        </div>
        {build.factory && (
          <div className="build-facts__item">
            <dt className="label">{build.status === "completed" ? "Built by" : "Factory"}</dt>
            <dd className="build-facts__factory">
              <span title={build.factory.miner_hotkey}>{shortHotkey(build.factory.miner_hotkey)}</span>
              {" · "}
              <span title={build.factory.image}>{shortImage(build.factory.image)}</span>
            </dd>
          </div>
        )}
        {conversation && (
          <div className="build-facts__item">
            <dt className="label">Interview</dt>
            <dd>{conversation}</dd>
          </div>
        )}
      </dl>
      <Dialog
        open={planOpen}
        title={build.project_name}
        onClose={() => {
          setPlanOpen(false);
        }}
        wide
        initialFocus="title"
      >
        <div className="dialog__body">
          <p className="build-facts__summary">{build.summary}</p>
          <Markdown>{build.specification}</Markdown>
        </div>
        <div className="dialog__actions">
          <button
            type="button"
            className="button button--outline"
            onClick={() => {
              setPlanOpen(false);
            }}
          >
            Close
          </button>
        </div>
      </Dialog>
    </section>
  );
}

function factsTitle(build: Build): string {
  if (build.status === "completed") {
    return "What was built";
  }
  return buildStopped(build) ? "What was ordered" : "What is being built";
}
