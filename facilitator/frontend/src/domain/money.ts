import type { Money } from "../api/types";

/** Formats an amount for display, without cents when the amount is whole: `5.00 USD` becomes `$5`. */
export function formatMoney({ amount, currency }: Money): string {
  const value = Number(amount);
  const fractionDigits = Number.isInteger(value) ? 0 : 2;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(value);
}
