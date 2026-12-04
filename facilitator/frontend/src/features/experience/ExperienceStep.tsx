import { useId } from "react";
import type { Catalog, ExperienceLevel, Project } from "../../api/types";
import { StepHeading } from "../../ui/StepHeading";
import { ChoiceForm, type ChoiceOption } from "../wizard/ChoiceForm";
import { StepLayout, type WizardChrome } from "../wizard/StepLayout";

interface ExperienceStepProps {
  /** Null before the first choice creates the project. */
  project: Project | null;
  catalog: Catalog;
  chrome: WizardChrome;
}

/** Step 1: how technical the customer is, which decides how the factory words its questions. */
export function ExperienceStep({ project, catalog, chrome }: ExperienceStepProps) {
  return (
    <StepLayout chrome={chrome} aside={chrome.briefCard}>
      <StepHeading
        title="First, how technical are you?"
        subtitle="We’ll word our questions to match. You can change this any time before the build."
      />
      <ChoiceForm
        name="experience_level"
        legend="Your technical experience"
        options={catalog.experience_levels.map(toOption)}
        initialCode={project?.experience_level ?? null}
        changesFor={(code) => ({ experience_level: code })}
        nextStep="app_type"
        nextHint="Next: what kind of app you need"
      />
    </StepLayout>
  );
}

function toOption(level: ExperienceLevel): ChoiceOption {
  return {
    code: level.code,
    title: level.label,
    description: (
      <>
        <span className="choice-form__tagline">{level.tagline}</span>{" "}
        <span className="choice-form__audience">{level.audience}</span>
      </>
    ),
    details: <ExampleQuestions questions={level.example_questions} />,
  };
}

function ExampleQuestions({ questions }: { questions: readonly string[] }) {
  const titleId = useId();
  return (
    <div className="choice-form__examples">
      <p id={titleId} className="choice-form__examples-title">
        You’ll get questions like these
      </p>
      <ul className="square-list" aria-labelledby={titleId}>
        {questions.map((question) => (
          <li key={question}>{question}</li>
        ))}
      </ul>
    </div>
  );
}
