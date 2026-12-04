import { useState, type ReactNode } from "react";
import type { PatchableStep, ProjectChanges } from "../../api/types";
import { useUpdateProject } from "../../state/projectMutations";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { RadioCard } from "../../ui/RadioCard";
import { ContinueAction } from "./StepActions";
import "./ChoiceForm.css";

export interface ChoiceOption {
  code: string;
  title: string;
  description: ReactNode;
  /** Shown inside the option while it is selected. */
  details?: ReactNode;
}

interface ChoiceFormProps {
  name: string;
  legend: string;
  options: readonly ChoiceOption[];
  initialCode: string | null;
  /** The project change that stores a choice. */
  changesFor: (code: string) => ProjectChanges;
  nextStep: PatchableStep;
  nextHint: string;
}

/**
 * A wizard step with one choice among cards.
 *
 * The choice is saved as soon as it is made, so a refresh keeps it; Continue saves it again with the next step.
 */
export function ChoiceForm({ name, legend, options, initialCode, changesFor, nextStep, nextHint }: ChoiceFormProps) {
  const [selected, setSelected] = useState(initialCode);
  const [storedCode, setStoredCode] = useState(initialCode);
  // Follow the stored choice only when starting over clears it: other changes echo clicks this form already shows.
  if (initialCode !== storedCode) {
    setStoredCode(initialCode);
    if (initialCode === null) {
      setSelected(null);
    }
  }
  const saveChoice = useUpdateProject();
  const advance = useUpdateProject();

  const choose = (code: string) => {
    setSelected(code);
    saveChoice.mutate(changesFor(code));
  };

  const proceed = () => {
    if (selected !== null) {
      advance.mutate({ ...changesFor(selected), step: nextStep });
    }
  };

  return (
    <>
      <fieldset className="choice-form">
        <legend className="visually-hidden">{legend}</legend>
        {options.map((option) => (
          <RadioCard
            key={option.code}
            name={name}
            value={option.code}
            title={option.title}
            checked={selected === option.code}
            onSelect={choose}
            description={option.description}
            details={option.details}
          />
        ))}
      </fieldset>
      <ErrorNotice error={advance.error ?? saveChoice.error} />
      <ContinueAction onContinue={proceed} disabled={selected === null} pending={advance.isPending} hint={nextHint} />
    </>
  );
}
