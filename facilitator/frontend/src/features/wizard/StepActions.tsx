import { ArrowRightIcon } from "../../ui/icons";
import "./StepActions.css";

interface ContinueActionProps {
  onContinue: () => void;
  disabled?: boolean;
  pending?: boolean;
  /** What the next step is about, shown beside the button. */
  hint: string;
}

export function ContinueAction({ onContinue, disabled = false, pending = false, hint }: ContinueActionProps) {
  return (
    <div className="step-actions">
      <button
        type="button"
        className="button button--primary step-actions__button"
        disabled={disabled || pending}
        onClick={onContinue}
      >
        Continue
        <ArrowRightIcon className="button__icon" />
      </button>
      <p className="step-actions__hint muted">{hint}</p>
    </div>
  );
}
