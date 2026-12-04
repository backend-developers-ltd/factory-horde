import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

type Preparation = () => void;

/** What the wizard step on screen does before the wizard moves to another step. */
class LeavingStep {
  #prepare: Preparation | null = null;

  /** Returns a function that removes `prepare` again. */
  register(prepare: Preparation): () => void {
    this.#prepare = prepare;
    return () => {
      if (this.#prepare === prepare) {
        this.#prepare = null;
      }
    };
  }

  prepare(): void {
    this.#prepare?.();
  }
}

const LeavingStepContext = createContext<LeavingStep | null>(null);

export function LeavingStepProvider({ children }: { children: ReactNode }) {
  const [leavingStep] = useState(() => new LeavingStep());
  return <LeavingStepContext value={leavingStep}>{children}</LeavingStepContext>;
}

/**
 * Runs `prepare` whenever the wizard is about to leave the step that calls this hook, before the request that moves
 * it; project changes that `prepare` starts therefore reach the facilitator first.
 */
export function useBeforeLeavingStep(prepare: Preparation): void {
  const leavingStep = useContext(LeavingStepContext);
  useEffect(() => leavingStep?.register(prepare), [leavingStep, prepare]);
}

/** Returns a function that lets the step on screen prepare to be left. */
export function usePrepareToLeaveStep(): Preparation {
  const leavingStep = useContext(LeavingStepContext);
  return () => {
    leavingStep?.prepare();
  };
}
