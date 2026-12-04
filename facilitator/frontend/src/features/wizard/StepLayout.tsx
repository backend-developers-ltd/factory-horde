import type { ReactNode } from "react";
import type { WizardStep } from "../../api/types";
import { Columns } from "../../ui/Columns";
import { StepProgress } from "./StepProgress";

/** The parts every wizard step shows around its own content. */
export interface WizardChrome {
  step: WizardStep;
  /** The folded brief on phones, null on wider screens. */
  briefBar: ReactNode;
  /** The brief side card on wider screens, null on phones. */
  briefCard: ReactNode;
}

/** The step progress followed, on phones, by the folded brief. */
export function WizardLead({ chrome }: { chrome: WizardChrome }) {
  return (
    <>
      <StepProgress step={chrome.step} />
      {chrome.briefBar}
    </>
  );
}

interface StepLayoutProps {
  chrome: WizardChrome;
  aside?: ReactNode;
  children: ReactNode;
}

export function StepLayout({ chrome, aside, children }: StepLayoutProps) {
  return (
    <Columns aside={aside}>
      <WizardLead chrome={chrome} />
      {children}
    </Columns>
  );
}
