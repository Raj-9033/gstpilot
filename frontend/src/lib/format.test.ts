// Run with `npm test` (Node's built-in runner; Node strips the TypeScript types).
import assert from "node:assert/strict";
import { test } from "node:test";
import { formatINR, formatPct, formatRate, formatUSD } from "./format.ts";

test("INR uses Indian grouping and keeps paise exact", () => {
  assert.equal(formatINR("1234567.89"), "₹12,34,567.89");
  assert.equal(formatINR("612345.10"), "₹6,12,345.10");
  assert.equal(formatINR("0"), "₹0.00");
  // Beyond float precision: a Number round-trip would print ...409.98 here.
  assert.equal(formatINR("90071992547409.99"), "₹9,00,71,99,25,47,409.99");
});

test("USD costs keep sub-cent precision", () => {
  assert.equal(formatUSD("0.000412"), "$0.000412");
  assert.equal(formatUSD("0.05"), "$0.05");
});

test("non-decimal and missing values are not coerced", () => {
  assert.equal(formatINR("n/a"), "n/a");
  assert.equal(formatINR(null), "—");
});

test("unit rates keep sub-paisa digits", () => {
  assert.equal(formatRate("6.625"), "₹6.625");
  assert.equal(formatRate("8.6"), "₹8.60");
  assert.equal(formatRate("1234.123456"), "₹1,234.123456");
});

test("unmeasured metrics are not shown as zero", () => {
  assert.equal(formatPct(null), "—");
  assert.equal(formatPct(0.97), "97.0%");
});
