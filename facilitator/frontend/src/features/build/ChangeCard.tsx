import { useId, useState, type ReactNode, type SubmitEvent } from "react";
import { ApiKey } from "../../api/apiKey";
import { formErrors } from "../../api/errorMessages";
import type { PaymentMethod } from "../../api/types";
import type { VersionHistory } from "../../domain/versions";
import { useRequestChange } from "../../state/projectMutations";
import { Field } from "../../ui/Field";
import { ArrowRightIcon } from "../../ui/icons";
import { RadioCard } from "../../ui/RadioCard";

const FIELDS = ["text", "payment_method", "api_key"] as const;

const KEY_HINT =
  "A Claude API key from Claude Console, or an OpenRouter API key. It pays for this change only and is never " +
  "stored, so you paste it for every change.";

interface ChangeCardProps {
  history: VersionHistory;
  /** Why no change can start now; null when one can. */
  blocker: string | null;
  /** The methods that are available now, as the catalog lists them. */
  methods: readonly PaymentMethod[];
  /** The longest request the facilitator takes. */
  maxLength: number;
  /** The request to start from, such as one that failed; empty for a new one. */
  initialText?: string;
}

/** Asks the factory to change the current version, or says why that is not possible now. */
export function ChangeCard({ history, blocker, methods, maxLength, initialText = "" }: ChangeCardProps) {
  const titleId = useId();
  let body: ReactNode;
  if (blocker !== null) {
    body = <p className="change-card__intro">{blocker}</p>;
  } else if (methods.length === 0) {
    body = (
      <p className="change-card__intro">
        A change can’t be asked for at the moment because no payment method is available. Check back later.
      </p>
    );
  } else {
    body = (
      <>
        <p className="change-card__intro">
          Say what should be different. The factory changes only that and keeps the rest of your {history.noun}. You
          get the result as version {history.next}.
        </p>
        <ChangeForm methods={methods} maxLength={maxLength} initialText={initialText} />
      </>
    );
  }
  return (
    <section className="card change-card" aria-labelledby={titleId}>
      <div className="change-card__head">
        <h2 id={titleId} className="card__title">
          Change something
        </h2>
        {body}
      </div>
    </section>
  );
}

interface ChangeFormProps {
  methods: readonly PaymentMethod[];
  maxLength: number;
  initialText: string;
}

/**
 * The request and its payment, asked for as the plan's payment is.
 *
 * The API key leaves the form state the moment the request is sent, so it is never shown again.
 */
function ChangeForm({ methods, maxLength, initialText }: ChangeFormProps) {
  const [text, setText] = useState(initialText);
  const [textMissing, setTextMissing] = useState(false);
  const [methodCode, setMethodCode] = useState(methods[0]?.code ?? null);
  const [apiKey, setApiKey] = useState("");
  const [keyMissing, setKeyMissing] = useState(false);
  const requestChange = useRequestChange();
  const selected = methods.find((method) => method.code === methodCode) ?? null;

  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (selected === null) {
      return;
    }
    const key = selected.requires_api_key ? new ApiKey(apiKey) : null;
    const noText = text.trim() === "";
    const noKey = key?.isBlank ?? false;
    setTextMissing(noText);
    setKeyMissing(noKey);
    if (noText || noKey) {
      return;
    }
    setApiKey("");
    requestChange.mutate({ text, paymentMethod: selected.code, apiKey: key });
  };

  const errors = formErrors(requestChange.error, FIELDS);
  const textError = textMissing ? "Write what should change." : (errors.fields.text ?? null);
  const keyError = keyMissing ? "Enter your API key." : (errors.fields.api_key ?? null);

  return (
    <form className="change-card__form" onSubmit={submit} noValidate>
      <Field label="What should change?" error={textError}>
        {(control) => (
          <textarea
            {...control}
            className="field__input field__input--multiline change-card__text"
            placeholder="For example: add a map under the contact section"
            maxLength={maxLength}
            value={text}
            onChange={(event) => {
              setText(event.target.value);
              setTextMissing(false);
            }}
          />
        )}
      </Field>
      {methods.length > 1 && (
        <fieldset className="change-card__methods">
          <legend className="label change-card__legend">Payment method</legend>
          {methods.map((method) => (
            <RadioCard
              key={method.code}
              name="change_payment_method"
              value={method.code}
              title={method.label}
              checked={method.code === selected?.code}
              onSelect={setMethodCode}
              description={method.description}
            />
          ))}
        </fieldset>
      )}
      {errors.fields.payment_method && (
        <p className="field__error" role="alert">
          {errors.fields.payment_method}
        </p>
      )}
      {selected?.requires_api_key && (
        <Field label="API key" error={keyError} hint={KEY_HINT}>
          {(control) => (
            <input
              {...control}
              className="field__input change-card__key"
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="Paste your key here"
              value={apiKey}
              onChange={(event) => {
                setApiKey(event.target.value);
                setKeyMissing(false);
              }}
            />
          )}
        </Field>
      )}
      {errors.general && (
        <p className="notice notice--error" role="alert">
          {errors.general}
        </p>
      )}
      {requestChange.isError && selected?.requires_api_key && (
        <p className="field__hint">The key field was cleared for your safety. Paste the key again to retry.</p>
      )}
      <button
        type="submit"
        className="button button--primary button--block change-card__submit"
        disabled={selected === null || requestChange.isPending}
      >
        {requestChange.isPending ? "Sending the change…" : "Make the change"}
        <ArrowRightIcon className="button__icon" />
      </button>
    </form>
  );
}
