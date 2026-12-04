import { useRef, useState } from "react";
import { formErrors } from "../../api/errorMessages";
import type { Catalog, Project } from "../../api/types";
import type { IdeaDraft } from "../../state/ideaDraftStore";
import { useOpenInterview } from "../../state/projectMutations";
import { Field } from "../../ui/Field";
import { StepHeading } from "../../ui/StepHeading";
import { ContinueAction } from "../wizard/StepActions";
import { StepLayout, type WizardChrome } from "../wizard/StepLayout";
import { useIdeaDraft } from "./useIdeaDraft";
import "./IdeaStep.css";

const FIELDS = ["name", "description"] as const;

type IdeaField = (typeof FIELDS)[number];

type IdeaErrors = Partial<Record<IdeaField, string>>;

const MISSING_MESSAGES: Record<IdeaField, string> = {
  name: "Give your app a name.",
  description: "Describe what you want to build.",
};

interface IdeaStepProps {
  project: Project;
  catalog: Catalog;
  chrome: WizardChrome;
}

/** Step 3: the app's name and the customer's own description; continuing hands the brief to the factory. */
export function IdeaStep({ project, catalog, chrome }: IdeaStepProps) {
  const { draft, change: changeDraft, save, isSaving, saveError, autosaveError } = useIdeaDraft(project);
  const [missing, setMissing] = useState<IdeaErrors>({});
  const inputRefs = { name: useRef<HTMLInputElement>(null), description: useRef<HTMLTextAreaElement>(null) };
  const openInterview = useOpenInterview();

  const change = (field: IdeaField, value: string) => {
    changeDraft(field, value);
    setMissing((current) => ({ ...current, [field]: undefined }));
  };

  const proceed = () => {
    const problems = findMissing(draft);
    setMissing(problems);
    const firstMissing = FIELDS.find((field) => problems[field] !== undefined);
    if (firstMissing !== undefined) {
      inputRefs[firstMissing].current?.focus();
      return;
    }
    save(() => {
      openInterview.mutate();
    });
  };

  const serverErrors = formErrors(saveError ?? openInterview.error ?? autosaveError, FIELDS);
  const errorFor = (field: IdeaField) => missing[field] ?? serverErrors.fields[field] ?? null;

  return (
    <StepLayout chrome={chrome} aside={chrome.briefCard}>
      <StepHeading
        title="What should we build?"
        subtitle="Give your app a name and describe it in your own words. The factory will ask about anything that is unclear."
      />
      <div className="idea-form">
        <Field label="App name" error={errorFor("name")}>
          {(control) => (
            <input
              {...control}
              ref={inputRefs.name}
              className="field__input"
              type="text"
              autoComplete="off"
              maxLength={catalog.limits.name_max_length}
              placeholder="e.g. Maple Street Bakery"
              value={draft.name}
              onChange={(event) => {
                change("name", event.target.value);
              }}
            />
          )}
        </Field>
        <Field
          label="What do you want to build?"
          hint="Who will use it, and what should they be able to do? Plain words are fine."
          error={errorFor("description")}
        >
          {(control) => (
            <textarea
              {...control}
              ref={inputRefs.description}
              className="field__input field__input--multiline"
              maxLength={catalog.limits.description_max_length}
              placeholder="e.g. A simple website for my bakery, so people can see what we sell and when we’re open."
              value={draft.description}
              onChange={(event) => {
                change("description", event.target.value);
              }}
            />
          )}
        </Field>
      </div>
      {serverErrors.general && (
        <p className="notice notice--error" role="alert">
          {serverErrors.general}
        </p>
      )}
      <ContinueAction
        onContinue={proceed}
        pending={isSaving || openInterview.isPending}
        hint={continueHint(project)}
      />
    </StepLayout>
  );
}

/** What Continue leads to; a closed interview sends nothing more to the factory. */
function continueHint(project: Project): string {
  switch (project.interview.status) {
    case "not_started":
      return "Next: the factory asks a few questions";
    case "closed":
      return project.plan === null
        ? "Next: back to the interview."
        : "Next: back to the interview. Your changes are added to the plan.";
    default:
      return "Next: back to the interview. The factory will see what you changed.";
  }
}

function findMissing(draft: IdeaDraft): IdeaErrors {
  return Object.fromEntries(
    FIELDS.filter((field) => draft[field].trim() === "").map((field) => [field, MISSING_MESSAGES[field]]),
  );
}
