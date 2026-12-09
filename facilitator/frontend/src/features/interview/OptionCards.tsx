import { useState } from "react";
import type { InterviewOption } from "../../api/types";
import { Dialog } from "../../ui/Dialog";

/** What a screen reader says for an option's picture; the factory gives no description of the picture itself. */
function pictureAlt(option: InterviewOption): string {
  return `Picture of “${option.label}”`;
}

interface OptionCardsProps {
  options: readonly InterviewOption[];
  /** Sends the label of the picked option; without it the cards cannot be picked for now. */
  onPick?: (label: string) => void;
}

/** The latest question's answers with a picture, as cards that are large enough to judge and can be picked. */
export function OptionCards({ options, onPick }: OptionCardsProps) {
  const [enlarged, setEnlarged] = useState<InterviewOption | null>(null);
  return (
    <>
      <ul className="option-cards" aria-label="Choices">
        {options.map((option) => (
          <li key={option.label} className="option-card">
            {option.image_url !== null && (
              <button
                type="button"
                className="option-card__picture"
                aria-label={`Show the picture of “${option.label}” larger`}
                onClick={() => {
                  setEnlarged(option);
                }}
              >
                <img src={option.image_url} alt={pictureAlt(option)} className="option-card__image" />
              </button>
            )}
            <div className="option-card__body">
              <p className="option-card__label">{option.label}</p>
              {option.description !== null && <p className="option-card__description">{option.description}</p>}
              <button
                type="button"
                className="button button--outline option-card__pick"
                aria-label={`Choose “${option.label}”`}
                disabled={onPick === undefined}
                onClick={() => {
                  onPick?.(option.label);
                }}
              >
                Choose
              </button>
            </div>
          </li>
        ))}
      </ul>
      <Dialog
        open={enlarged !== null}
        title={enlarged?.label ?? ""}
        onClose={() => {
          setEnlarged(null);
        }}
        wide
      >
        {enlarged?.image_url != null && (
          <div className="dialog__body">
            <img src={enlarged.image_url} alt={pictureAlt(enlarged)} className="option-zoom__image" />
            {enlarged.description !== null && <p>{enlarged.description}</p>}
          </div>
        )}
        <div className="dialog__actions">
          <button
            type="button"
            className="button button--outline"
            onClick={() => {
              setEnlarged(null);
            }}
          >
            Close
          </button>
          {enlarged !== null && (
            <button
              type="button"
              className="button button--primary"
              disabled={onPick === undefined}
              onClick={() => {
                onPick?.(enlarged.label);
                setEnlarged(null);
              }}
            >
              Choose “{enlarged.label}”
            </button>
          )}
        </div>
      </Dialog>
    </>
  );
}

/** An earlier question's answers with a picture, or any read back: small previews with their labels, not controls. */
export function OptionThumbnails({ options }: { options: readonly InterviewOption[] }) {
  return (
    <ul className="option-thumbnails" aria-label="Choices offered">
      {options.map((option) => (
        <li key={option.label} className="option-thumbnail">
          {option.image_url !== null && (
            <img src={option.image_url} alt={pictureAlt(option)} className="option-thumbnail__image" />
          )}
          <span className="option-thumbnail__label">{option.label}</span>
        </li>
      ))}
    </ul>
  );
}
