// Display formatting. Intl.NumberFormat formats decimal strings exactly (no float rounding),
// so money stays a string from the API to the screen.

const DECIMAL = /^-?\d+(\.\d+)?$/;

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const usd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
});
const dateTime = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short" });

const asDecimal = (value: string) => value as Intl.StringNumericLiteral;

/** "1234567.89" -> "₹12,34,567.89". Non-decimal input is returned as-is, null as an em dash. */
export function formatINR(value: string | null | undefined): string {
  if (value == null) return "—";
  return DECIMAL.test(value) ? inr.format(asDecimal(value)) : value;
}

/** "0.000412" -> "$0.000412". */
export function formatUSD(value: string | null | undefined): string {
  if (value == null) return "—";
  return DECIMAL.test(value) ? usd.format(asDecimal(value)) : value;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : dateTime.format(d);
}

export const formatPct = (ratio: number) => `${(ratio * 100).toFixed(1)}%`;
