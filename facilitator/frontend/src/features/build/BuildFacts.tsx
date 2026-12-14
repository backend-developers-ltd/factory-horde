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
  /** The build's place among the project's versions, such as "2 of 3"; null when there is nothing to say. */
  version?: string | null;
}

/** What the build is for, with the plan it builds. */
export function BuildFacts({ build, appTypeLabel, conversation, version = null }: BuildFactsProps) {
  const titleId = useId();
  const [planOpen, setPlanOpen] = useState(false);
  const paidWith = paidWithLabel(build);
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
        {version !== null && (
          <div className="build-facts__item">
            <dt className="label">Version</dt>
            <dd>{version}</dd>
          </div>
        )}
        {build.change_request !== null && (
          <div className="build-facts__item">
            <dt className="label">Change</dt>
            <dd className="build-facts__change">{build.change_request}</dd>
          </div>
        )}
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
        {paidWith && (
          <div className="build-facts__item">
            <dt className="label">Paid with</dt>
            <dd>{paidWith}</dd>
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

/** What paid for the build, in words fit for anyone with the share link; null until the factory reports it. */
function paidWithLabel(build: Build): string | null {
  if (build.payment_method === "free") {
    return "Free of charge";
  }
  switch (build.paid_with) {
    case "subscription_token":
      return "A Claude subscription";
    case "openrouter_key":
      return "An OpenRouter API key";
    case "api_key":
      return "An Anthropic API key";
    case "runner":
      return "The factory’s own account (the key given was not used)";
    case null:
      return null;
  }
}

function factsTitle(build: Build): string {
  if (build.status === "completed") {
    return "What was built";
  }
  return buildStopped(build) ? "What was ordered" : "What is being built";
}
