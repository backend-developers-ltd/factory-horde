import type { WizardStep } from "../api/types";
import { usePrepareToLeaveStep } from "./leavingStep";
import { useOpenInterview, useUpdateProject } from "./projectMutations";

export interface StepNavigation {
  goTo: (step: WizardStep) => void;
  isPending: boolean;
  /** Why the last move failed, or null. */
  error: Error | null;
}

/**
 * Moves the wizard to another step.
 *
 * The interview is entered through `POST project/interview/`, which also tells the factory about brief changes;
 * every other step is stored with `PATCH project/`. The step on screen first queues its unsaved changes, so the move
 * sees them.
 */
export function useStepNavigation(): StepNavigation {
  const updateProject = useUpdateProject();
  const openInterview = useOpenInterview();
  const prepareToLeaveStep = usePrepareToLeaveStep();

  const goTo = (step: WizardStep) => {
    updateProject.reset();
    openInterview.reset();
    prepareToLeaveStep();
    if (step === "interview") {
      openInterview.mutate();
    } else {
      updateProject.mutate({ step });
    }
  };

  return {
    goTo,
    isPending: updateProject.isPending || openInterview.isPending,
    error: updateProject.error ?? openInterview.error,
  };
}
