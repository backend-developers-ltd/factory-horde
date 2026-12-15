import { useId, useState } from "react";
import type { Catalog, ShareToken } from "../../api/types";
import { Field } from "../../ui/Field";
import { PaymentForm } from "../review/PaymentForm";
import "../review/Review.css";

/** Asks the factory to change the current version, paid for as the build was. */
export function ChangeCard({
  catalog,
  base,
  initialText,
}: {
  catalog: Catalog;
  /** The current version's share token. */
  base: ShareToken;
  initialText: string;
}) {
  const titleId = useId();
  const methods = catalog.payment_methods;
  const [text, setText] = useState(initialText);
  const [methodCode, setMethodCode] = useState(methods[0]?.code);
  return (
    <section className="card run-card" aria-labelledby={titleId}>
      <h2 id={titleId} className="card__title">
        Change something
      </h2>
      <PaymentForm
        methods={methods}
        selected={methods.find((method) => method.code === methodCode) ?? null}
        onSelect={setMethodCode}
        change={{ text, base }}
      >
        <Field label="What should change?" hint="The factory changes only that and keeps the rest.">
          {(control) => (
            <textarea
              {...control}
              className="field__input field__input--multiline"
              maxLength={catalog.limits.message_max_length}
              value={text}
              onChange={(event) => {
                setText(event.target.value);
              }}
            />
          )}
        </Field>
      </PaymentForm>
    </section>
  );
}
