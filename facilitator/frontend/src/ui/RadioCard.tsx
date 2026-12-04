import { useId, type ReactNode } from "react";
import { classNames } from "./classNames";
import "./RadioCard.css";

interface RadioCardProps {
  name: string;
  value: string;
  title: string;
  checked: boolean;
  onSelect: (value: string) => void;
  disabled?: boolean;
  /** Lines under the title; they also describe the radio button to assistive technology. */
  description: ReactNode;
  /** Shown inside the card only while it is selected. */
  details?: ReactNode;
}

/** One option of a radio group, drawn as a card. */
export function RadioCard({ name, value, title, checked, onSelect, disabled, description, details }: RadioCardProps) {
  const inputId = useId();
  const titleId = useId();
  const descriptionId = useId();
  return (
    <div className={classNames("radio-card", checked && "radio-card--checked")}>
      <label className="radio-card__choice" htmlFor={inputId}>
        <input
          id={inputId}
          className="radio-card__input"
          type="radio"
          name={name}
          value={value}
          checked={checked}
          disabled={disabled}
          aria-labelledby={titleId}
          aria-describedby={descriptionId}
          onChange={() => {
            onSelect(value);
          }}
        />
        <span className="radio-card__text">
          <span id={titleId} className="radio-card__title">
            {title}
          </span>
          <span id={descriptionId} className="radio-card__description">
            {description}
          </span>
        </span>
      </label>
      {checked && details && <div className="radio-card__details">{details}</div>}
    </div>
  );
}
