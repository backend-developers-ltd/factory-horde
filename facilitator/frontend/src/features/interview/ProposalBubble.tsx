import type { InterviewMessage, Plan } from "../../api/types";
import { classNames } from "../../ui/classNames";
import { Markdown } from "../../ui/Markdown";

interface ProposalBubbleProps {
  message: InterviewMessage;
  /** The full plan, given only for the current proposal. */
  plan: Plan | null;
  /** True when this proposal ended the questions and the customer can still ask for changes. */
  invitesChanges: boolean;
}

/** A plan proposed by the factory; a newer proposal replaces it as the current design. */
export function ProposalBubble({ message, plan, invitesChanges }: ProposalBubbleProps) {
  const current = message.is_current_proposal;
  return (
    <article
      className={classNames("proposal", current ? "proposal--current" : "proposal--superseded")}
      aria-label={current ? "Current plan" : "Earlier plan"}
    >
      <div className="proposal__head">
        <p className="label">The factory’s plan</p>
        <span className={classNames("pill", !current && "pill--quiet")}>
          {current ? "Current plan" : "Replaced by a newer plan"}
        </span>
      </div>
      <p className="proposal__summary">{message.text}</p>
      {plan && (
        <details className="proposal__details">
          <summary>Read the full plan</summary>
          <Markdown>{plan.specification}</Markdown>
        </details>
      )}
      {invitesChanges && (
        <p className="proposal__note">
          The factory has no more questions. Review the plan, or write below if you want to change something.
        </p>
      )}
    </article>
  );
}
