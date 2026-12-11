import { useState, type SubmitEvent } from "react";
import { ApiKey } from "../../api/apiKey";
import { formErrors } from "../../api/errorMessages";
import type { PaymentMethod, Stock } from "../../api/types";
import { useStartBuild } from "../../state/projectMutations";
import { Field } from "../../ui/Field";
import { ArrowRightIcon } from "../../ui/icons";
import { RadioCard } from "../../ui/RadioCard";

const FIELDS = ["payment_method", "api_key", "stock"] as const;

const STOCK_NOTICE = "Used when the factory supports it";

const KEY_NOTICE =
  "We don’t check the key in advance. Giving a valid key for the AI provider the factory uses is your " +
  "responsibility. If the key is wrong, the build stops and tells you why.";

interface PaymentFormProps {
  /** The methods that are available now; the catalog lists no others. */
  methods: readonly PaymentMethod[];
  selected: PaymentMethod | null;
  onSelect: (code: string) => void;
  /** The stocks the customer may bring a key for; the stock block is left out when there are none. */
  stocks: readonly Stock[];
}

/**
 * Pays for the build with the chosen method and starts it, with a stock's key when the customer picks a stock.
 *
 * The keys leave the form state the moment the order is sent, so they are never shown again.
 */
export function PaymentForm({ methods, selected, onSelect, stocks }: PaymentFormProps) {
  const [apiKey, setApiKey] = useState("");
  const [keyMissing, setKeyMissing] = useState(false);
  const [stockProvider, setStockProvider] = useState("");
  const [stockKey, setStockKey] = useState("");
  const [stockKeyMissing, setStockKeyMissing] = useState(false);
  const startBuild = useStartBuild();
  const pickedStock = stocks.find((stock) => stock.provider === stockProvider) ?? null;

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
    const stock = pickedStock ? { provider: pickedStock.provider, apiKey: new ApiKey(stockKey) } : null;
    if (key?.isBlank || stock?.apiKey.isBlank) {
      setKeyMissing(Boolean(key?.isBlank));
      setStockKeyMissing(Boolean(stock?.apiKey.isBlank));
      return;
    }
    setApiKey("");
    setStockKey("");
    startBuild.mutate({ paymentMethod: selected.code, apiKey: key, stock });
  };

  const errors = formErrors(startBuild.error, FIELDS);
  const keyError = keyMissing ? "Enter your API key." : (errors.fields.api_key ?? null);
  const stockError = stockKeyMissing ? "Enter your key for this stock." : (errors.fields.stock ?? null);
  const clearedKeys = [selected?.requires_api_key, pickedStock !== null].filter(Boolean).length;

  return (
    <form className="payment-form" onSubmit={submit} noValidate>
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
      {stocks.length > 0 && (
        <Field label="Stock photos (optional)" error={pickedStock ? null : stockError}>
          {(control) => (
            <select
              {...control}
              className="field__input"
              value={stockProvider}
              onChange={(event) => {
                setStockProvider(event.target.value);
                setStockKey("");
                setStockKeyMissing(false);
              }}
            >
              <option value="">None</option>
              {stocks.map((stock) => (
                <option key={stock.provider} value={stock.provider}>
                  {stock.label}
                </option>
              ))}
            </select>
          )}
        </Field>
      )}
      {pickedStock && (
        <div className="payment-form__stock-key">
          <Field label={`${pickedStock.label} API key`} error={stockError} hint={STOCK_NOTICE}>
            {(control) => (
              <input
                {...control}
                className="field__input payment-form__key"
                type="password"
                autoComplete="off"
                spellCheck={false}
                placeholder="Paste your key here"
                value={stockKey}
                onChange={(event) => {
                  setStockKey(event.target.value);
                  setStockKeyMissing(false);
                }}
              />
            )}
          </Field>
        </div>
      )}
      {errors.general && (
        <p className="notice notice--error" role="alert">
          {errors.general}
        </p>
      )}
      {startBuild.isError && clearedKeys === 1 && (
        <p className="field__hint">The key field was cleared for your safety. Paste the key again to retry.</p>
      )}
      {startBuild.isError && clearedKeys === 2 && (
        <p className="field__hint">The key fields were cleared for your safety. Paste the keys again to retry.</p>
      )}
      <button
        type="submit"
        className="button button--primary button--block payment-form__submit"
        disabled={selected === null || startBuild.isPending}
      >
        {startBuild.isPending ? "Starting the build…" : "Start the build"}
        <ArrowRightIcon className="button__icon" />
      </button>
      <p className="payment-form__lock muted">Once the build starts, the plan is locked.</p>
    </form>
  );
}
