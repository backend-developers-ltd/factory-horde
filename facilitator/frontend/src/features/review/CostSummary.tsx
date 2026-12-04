import type { Money, PaymentMethod } from "../../api/types";
import { formatMoney } from "../../domain/money";

interface CostSummaryProps {
  cost: Money | null;
  /** The chosen payment method, which decides who is charged. */
  method: PaymentMethod | null;
}

/** The factory's estimate of what the build costs. */
export function CostSummary({ cost, method }: CostSummaryProps) {
  return (
    <div className="cost">
      <dl className="cost__figure">
        <dt>Estimated cost</dt>
        {cost ? (
          <dd className="cost__value">about {formatMoney(cost)}</dd>
        ) : (
          <dd className="cost__missing">The factory did not estimate the cost</dd>
        )}
      </dl>
      <p className="cost__note muted">{chargeNote(method)}</p>
    </div>
  );
}

function chargeNote(method: PaymentMethod | null): string {
  if (method === null) {
    return "AI usage of the build";
  }
  return method.requires_api_key ? "AI usage, charged by your provider" : "AI usage, paid by the facilitator";
}
