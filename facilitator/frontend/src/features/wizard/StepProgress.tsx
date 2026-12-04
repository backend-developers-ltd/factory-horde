import type { WizardStep } from "../../api/types";
import { stepInfo, WIZARD_STEPS } from "../../domain/steps";
import { classNames } from "../../ui/classNames";
import "./StepProgress.css";

export function StepProgress({ step }: { step: WizardStep }) {
  const current = stepInfo(step);
  return (
    <div className="step-progress">
      <p className="step-progress__label">
        <span className="step-progress__count">
          Step {current.number} of {WIZARD_STEPS.length}
        </span>
        {" · "}
        {current.title}
      </p>
      <ol className="step-progress__track" aria-hidden="true">
        {WIZARD_STEPS.map(({ step: segment, number }) => (
          <li
            key={segment}
            className={classNames(
              "step-progress__segment",
              number < current.number && "step-progress__segment--done",
              number === current.number && "step-progress__segment--current",
            )}
          />
        ))}
      </ol>
    </div>
  );
}
