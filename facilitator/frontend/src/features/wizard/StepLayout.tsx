import type { ReactNode } from "react";
import { Link } from "react-router";
import type { WizardStep } from "../../api/types";
import { DASHBOARD_PATH } from "../../paths";
import { Columns } from "../../ui/Columns";
import { ArrowLeftIcon } from "../../ui/icons";
import { StepProgress } from "./StepProgress";
import "./StepLayout.css";

/** The parts every wizard step shows around its own content. */
export interface WizardChrome {
  step: WizardStep;
  /** The folded brief on phones, null on wider screens. */
  briefBar: ReactNode;
  /** The brief side card on wider screens, null on phones. */
  briefCard: ReactNode;
}

/** The way back to the dashboard and the step progress, followed on phones by the folded brief. */
export function WizardLead({ chrome }: { chrome: WizardChrome }) {
  return (
    <>
      <div className="wizard-lead">
        <Link to={DASHBOARD_PATH} className="link-button wizard-lead__back">
          <ArrowLeftIcon className="wizard-lead__back-icon" />
          Back to the scores
        </Link>
        <StepProgress step={chrome.step} />
      </div>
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
