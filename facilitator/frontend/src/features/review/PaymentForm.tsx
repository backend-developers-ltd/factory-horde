import { useState, type ReactNode, type SubmitEvent } from "react";
import { ApiKey } from "../../api/apiKey";
import { formErrors } from "../../api/errorMessages";
import type { PaymentMethod, ShareToken } from "../../api/types";
import { useRequestChange, useStartBuild } from "../../state/projectMutations";
import { Field } from "../../ui/Field";
import { ArrowRightIcon } from "../../ui/icons";
import { RadioCard } from "../../ui/RadioCard";

const FIELDS = ["payment_method", "api_key"] as const;

const KEY_NOTICE =
  "We don’t check the key in advance. Giving a valid key for the AI provider the factory uses is your " +
  "responsibility. If the key is wrong, the build stops and tells you why.";

interface PaymentFormProps {
  /** The methods that are available now; the catalog lists no others. */
  methods: readonly PaymentMethod[];
  selected: PaymentMethod | null;
  onSelect: (code: string) => void;
  /** The change to ask for in the current version `base`, asked for by `children`; leave out to start the build. */
  change?: { text: string; base: ShareToken };
  children?: ReactNode;
}

/**
 * Pays for the build with the chosen method and starts it.
 *
 * The API key leaves the form state the moment the order is sent, so it is never shown again.
 */
export function PaymentForm({ methods, selected, onSelect, change, children }: PaymentFormProps) {
  const [apiKey, setApiKey] = useState("");
  const [keyMissing, setKeyMissing] = useState(false);
  const startBuild = useStartBuild();
  const requestChange = useRequestChange();
  const order = change === undefined ? startBuild : requestChange;

  if (methods.length === 0) {
    return (
      <p className="notice payment-form__unavailable">
        A build can’t be ordered at the moment because no payment method is available. Your plan is saved, so you
        can come back and start the build later.
      </p>
    );
  }

  const submit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (selected === null) {
      return;
    }
    const key = selected.requires_api_key ? new ApiKey(apiKey) : null;
    if (key?.isBlank) {
      setKeyMissing(true);
      return;
    }
    setApiKey("");
    if (change === undefined) {
      startBuild.mutate({ paymentMethod: selected.code, apiKey: key });
    } else {
      requestChange.mutate({ ...change, paymentMethod: selected.code, apiKey: key });
    }
  };

  const errors = formErrors(order.error, FIELDS);
  const keyError = keyMissing ? "Enter your API key." : (errors.fields.api_key ?? null);

  return (
    <form className="payment-form" onSubmit={submit} noValidate>
      {children}
      <fieldset className="payment-form__methods">
        <legend className="label payment-form__legend">Payment method</legend>
        {methods.map((method) => (
          <RadioCard
            key={method.code}
            name="payment_method"
            value={method.code}
            title={method.label}
            checked={method.code === selected?.code}
            onSelect={onSelect}
            description={method.description}
          />
        ))}
      </fieldset>
      {errors.fields.payment_method && (
        <p className="field__error" role="alert">
          {errors.fields.payment_method}
        </p>
      )}
      {selected?.requires_api_key && (
        <Field label="API key" error={keyError} hint={KEY_NOTICE}>
          {(control) => (
            <input
              {...control}
              className="field__input payment-form__key"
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
      {order.isError && selected?.requires_api_key && (
        <p className="field__hint">The key field was cleared for your safety. Paste the key again to retry.</p>
      )}
      <button
        type="submit"
        className="button button--primary button--block payment-form__submit"
        disabled={selected === null || order.isPending || change?.text.trim() === ""}
      >
        {change === undefined ? (startBuild.isPending ? "Starting the build…" : "Start the build") : "Make the change"}
        <ArrowRightIcon className="button__icon" />
      </button>
      {change === undefined && <p className="payment-form__lock muted">Once the build starts, the plan is locked.</p>}
    </form>
  );
}
