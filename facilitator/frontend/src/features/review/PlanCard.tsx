import { useId } from "react";
import type { Plan } from "../../api/types";
import { useStepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { PencilIcon } from "../../ui/icons";
import { Markdown } from "../../ui/Markdown";

interface PlanCardProps {
  projectName: string;
  plan: Plan;
}

/** The factory's current plan, which is what gets built once the customer pays. */
export function PlanCard({ projectName, plan }: PlanCardProps) {
  const titleId = useId();
  const navigation = useStepNavigation();
  return (
    <article className="card plan-card" aria-labelledby={titleId}>
      <div className="plan-card__header">
        <h2 id={titleId} className="plan-card__title">
          {projectName}
        </h2>
        <p className="plan-card__summary">{plan.summary}</p>
      </div>
      <Markdown>{plan.specification}</Markdown>
      {plan.later_changes.length > 0 && (
        <section className="plan-card__later">
          <h3 className="label">Added after the plan</h3>
          <p className="muted">
            The factory closed the interview before you made these changes, so they are added to the plan as you
            wrote them.
          </p>
          <ul className="square-list">
            {plan.later_changes.map((change) => (
              <li key={change} className="plan-card__change">
                {change}
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="plan-card__footer">
        <button
          type="button"
          className="button button--outline"
          disabled={navigation.isPending}
          onClick={() => {
            navigation.goTo("interview");
          }}
        >
          <PencilIcon className="button__icon" />
          Change something
        </button>
        <p className="muted">Takes you back to the interview. Your answers stay.</p>
      </div>
      <ErrorNotice error={navigation.error} />
    </article>
  );
}
