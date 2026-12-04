import type { WizardStep } from "../api/types";

export interface StepInfo {
  step: WizardStep;
  number: number;
  title: string;
}

export const WIZARD_STEPS: readonly StepInfo[] = [
  { step: "experience", number: 1, title: "About you" },
  { step: "app_type", number: 2, title: "App type" },
  { step: "idea", number: 3, title: "Name and idea" },
  { step: "interview", number: 4, title: "Interview" },
  { step: "review", number: 5, title: "Review and pay" },
  { step: "build", number: 6, title: "Build and download" },
];

export function stepInfo(step: WizardStep): StepInfo {
  const info = WIZARD_STEPS.find((candidate) => candidate.step === step);
  if (info === undefined) {
    throw new Error(`Unknown wizard step: ${step}`);
  }
  return info;
}
