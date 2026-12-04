import type { AppType, Catalog, Project } from "../../api/types";
import { StepHeading } from "../../ui/StepHeading";
import { ChoiceForm, type ChoiceOption } from "../wizard/ChoiceForm";
import { StepLayout, type WizardChrome } from "../wizard/StepLayout";

interface AppTypeStepProps {
  project: Project;
  catalog: Catalog;
  chrome: WizardChrome;
}

/** Step 2: the kind of application the factory builds. */
export function AppTypeStep({ project, catalog, chrome }: AppTypeStepProps) {
  return (
    <StepLayout chrome={chrome} aside={chrome.briefCard}>
      <StepHeading
        title="What kind of app do you need?"
        subtitle="Pick the closest match. The factory asks about the details later."
      />
      <ChoiceForm
        name="app_type"
        legend="Type of application"
        options={catalog.app_types.map(toOption)}
        initialCode={project.app_type}
        changesFor={(code) => ({ app_type: code })}
        nextStep="idea"
        nextHint="Next: name your app and describe it"
      />
    </StepLayout>
  );
}

function toOption(appType: AppType): ChoiceOption {
  return {
    code: appType.code,
    title: appType.label,
    description: <span className="choice-form__tagline">{appType.description}</span>,
  };
}
