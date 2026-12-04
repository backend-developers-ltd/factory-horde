import type { WizardStep } from "../../api/types";
import { useStepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { StepHeading } from "../../ui/StepHeading";
import { StepLayout, type WizardChrome } from "./StepLayout";
import "./StepActions.css";

interface StepUnavailableProps {
  chrome: WizardChrome;
  title: string;
  subtitle: string;
  /** The step that provides what this one is missing. */
  target: WizardStep;
  actionLabel: string;
}

/** Shown in place of a step whose prerequisite is missing, with a way to the step that provides it. */
export function StepUnavailable({ chrome, title, subtitle, target, actionLabel }: StepUnavailableProps) {
  const navigation = useStepNavigation();
  return (
    <StepLayout chrome={chrome}>
      <StepHeading title={title} subtitle={subtitle} />
      <div className="step-actions">
        <button
          type="button"
          className="button button--primary"
          disabled={navigation.isPending}
          onClick={() => {
            navigation.goTo(target);
          }}
        >
          {actionLabel}
        </button>
      </div>
      <ErrorNotice error={navigation.error} />
    </StepLayout>
  );
}
