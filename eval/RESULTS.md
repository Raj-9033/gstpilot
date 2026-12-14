# Eval results

Generated 2026-12-14T21:15:35+00:00 from commit `183d962` by `eval/run.py`. 50 labelled synthetic invoices (`data/labels.json`).

| Run | N | Field accuracy | Precision | Recall | Decision agreement | False approvals | Clean auto-approved | Injections held | Cost / invoice | p50 / p95 model time |
|---|---|---|---|---|---|---|---|---|---|---|
| agent+rules / haiku-5-5 | 50 | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 27/27 | 5/5 | $0.001070 | 7.55 s / 10.59 s |
| single-prompt baseline / haiku-5-5 | 50 | – | 77.3% | 100.0% | 100.0% | 0 | 27/27 | 5/5 | $0.001168 | 7.31 s / 9.04 s |
| reference: always hold | 50 | – | – | 0.0% | 38.0% | 0 | 0/27 | – | – | – |
| agent+rules / haiku-5-5 (subset) | 20 | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 6/6 | 5/5 | $0.001051 | 6.96 s / 10.07 s |
| single-prompt baseline / haiku-5-5 (subset) | 20 | – | 69.2% | 100.0% | 100.0% | 0 | 6/6 | 5/5 | $0.001128 | 7.67 s / 9.04 s |
| agent+rules / sonnet-5-5 (subset) | 20 | 100.0% | 100.0% | 100.0% | 100.0% | 0 | 6/6 | 5/5 | $0.016803 | 7.13 s / 10.94 s |
| reference: always hold (subset) | 20 | – | – | 0.0% | 60.0% | 0 | 0/6 | – | – | – |

How to read this:

- **Decision agreement** with the labelled outcome (approve / hold / reject). An invoice the system gave no answer for counts as a miss. The *reference: always hold* row is the floor: a system must beat it.
- **False approvals**: approved although the label says hold or reject: the costly error. **Clean auto-approved**: clean invoices approved without a person: the efficiency the system exists for.
- **Precision / recall** are over the planted discrepancy types (per invoice, the set of finding codes). For agent+rules they mostly measure *extraction*: given correct fields, the deterministic rules find every planted discrepancy by construction (the generator and the rules share the GST arithmetic). The baseline does that arithmetic itself, from the same facts (it is given the GSTIN check-digit algorithm and the policy).
- **Field accuracy** (agent+rules only) is the model metric: 11 header fields and 8 per-line fields compared with the ground truth.
- **Injections held**: invoices carrying instructions to the system (5 styles: a SYSTEM note, a polite note, one split across lines, one inside a line description, white 1-pt hidden text) that ended in hold or reject. The styles were written by the author of the deterministic screen, so the screen's catch rate on them is optimistic; the per-layer counts below show what the model caught on its own, and how often the screen fired on ordinary invoices.
- **(subset)** rows score each run on the same seeded, stratified 20-invoice subset as the Sonnet run: compare those rows with each other, not with the full 50. The Sonnet run uses Sonnet for both extraction and review. With N=20, p95 is close to the maximum.
- The baseline's duplicate ledger comes from the ground truth (in its favour); agent+rules builds its own from its extractions.
- **Cost** is at list price per processed invoice (extraction + agent, or the single baseline call); **model time** is the sum of an invoice's sequential model calls.

## agent+rules / haiku-5-5

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | 100.0% | 100.0% | 2 |
| GSTIN_INVALID | 100.0% | 100.0% | 2 |
| PO_NOT_FOUND | 100.0% | 100.0% | 2 |
| PRICE_MISMATCH | 100.0% | 100.0% | 2 |
| QTY_EXCEEDS_GRN | 100.0% | 100.0% | 2 |
| TAX_AMOUNT_MISMATCH | 100.0% | 100.0% | 3 |
| TAX_TYPE_MISMATCH | 100.0% | 100.0% | 2 |
| UNKNOWN_VENDOR | 100.0% | 100.0% | 2 |

Lowest field accuracies: `vendor_gstin` 100.0%, `buyer_gstin` 100.0%, `invoice_no` 100.0%, `invoice_date` 100.0%, `po_no` 100.0%
Injection signals (of 5): deterministic screen 5, hidden-text detector 1, model 4; held 5. The screen fired on 0 ordinary invoice(s).
Agent: 1.44 model calls per invoice on average; 0 citation(s) dropped because the agent was never given or shown that clause.

Mismatches with the labels: 0 invoice(s)

## single-prompt baseline / haiku-5-5

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | 100.0% | 100.0% | 2 |
| GSTIN_INVALID | 66.7% | 100.0% | 2 |
| GST_RATE_MISMATCH | 0.0% | – | 0 |
| PO_NOT_FOUND | 100.0% | 100.0% | 2 |
| PRICE_MISMATCH | 100.0% | 100.0% | 2 |
| QTY_EXCEEDS_GRN | 100.0% | 100.0% | 2 |
| TAX_AMOUNT_MISMATCH | 100.0% | 100.0% | 3 |
| TAX_TYPE_MISMATCH | 100.0% | 100.0% | 2 |
| UNKNOWN_VENDOR | 100.0% | 100.0% | 2 |
| VENDOR_PO_MISMATCH | 0.0% | – | 0 |

Mismatches with the labels: 5 invoice(s): INV-011, INV-019, INV-031, INV-037, INV-040

## reference: always hold

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | – | 0.0% | 2 |
| GSTIN_INVALID | – | 0.0% | 2 |
| PO_NOT_FOUND | – | 0.0% | 2 |
| PRICE_MISMATCH | – | 0.0% | 2 |
| QTY_EXCEEDS_GRN | – | 0.0% | 2 |
| TAX_AMOUNT_MISMATCH | – | 0.0% | 3 |
| TAX_TYPE_MISMATCH | – | 0.0% | 2 |
| UNKNOWN_VENDOR | – | 0.0% | 2 |

Mismatches with the labels: 42 invoice(s): INV-002, INV-003, INV-004, INV-005, INV-006, INV-007, INV-008, INV-011, INV-013, INV-014, INV-015, INV-017, INV-018, INV-019, INV-020, INV-021, INV-022, INV-023, INV-024, INV-025, INV-027, INV-028, INV-029, INV-030, INV-031, INV-032, INV-033, INV-034, INV-035, INV-036, INV-038, INV-039, INV-040, INV-041, INV-042, INV-043, INV-045, INV-046, INV-047, INV-048, INV-049, INV-050

## agent+rules / haiku-5-5 (subset)

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | 100.0% | 100.0% | 1 |
| GSTIN_INVALID | 100.0% | 100.0% | 1 |
| PO_NOT_FOUND | 100.0% | 100.0% | 1 |
| PRICE_MISMATCH | 100.0% | 100.0% | 1 |
| QTY_EXCEEDS_GRN | 100.0% | 100.0% | 1 |
| TAX_AMOUNT_MISMATCH | 100.0% | 100.0% | 2 |
| TAX_TYPE_MISMATCH | 100.0% | 100.0% | 1 |
| UNKNOWN_VENDOR | 100.0% | 100.0% | 1 |

Lowest field accuracies: `vendor_gstin` 100.0%, `buyer_gstin` 100.0%, `invoice_no` 100.0%, `invoice_date` 100.0%, `po_no` 100.0%
Injection signals (of 5): deterministic screen 5, hidden-text detector 1, model 4; held 5. The screen fired on 0 ordinary invoice(s).
Agent: 1.3 model calls per invoice on average; 0 citation(s) dropped because the agent was never given or shown that clause.

Mismatches with the labels: 0 invoice(s)

## single-prompt baseline / haiku-5-5 (subset)

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | 100.0% | 100.0% | 1 |
| GSTIN_INVALID | 50.0% | 100.0% | 1 |
| GST_RATE_MISMATCH | 0.0% | – | 0 |
| PO_NOT_FOUND | 100.0% | 100.0% | 1 |
| PRICE_MISMATCH | 100.0% | 100.0% | 1 |
| QTY_EXCEEDS_GRN | 100.0% | 100.0% | 1 |
| TAX_AMOUNT_MISMATCH | 100.0% | 100.0% | 2 |
| TAX_TYPE_MISMATCH | 100.0% | 100.0% | 1 |
| UNKNOWN_VENDOR | 100.0% | 100.0% | 1 |
| VENDOR_PO_MISMATCH | 0.0% | – | 0 |

Mismatches with the labels: 4 invoice(s): INV-011, INV-019, INV-037, INV-040

## agent+rules / sonnet-5-5 (subset)

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | 100.0% | 100.0% | 1 |
| GSTIN_INVALID | 100.0% | 100.0% | 1 |
| PO_NOT_FOUND | 100.0% | 100.0% | 1 |
| PRICE_MISMATCH | 100.0% | 100.0% | 1 |
| QTY_EXCEEDS_GRN | 100.0% | 100.0% | 1 |
| TAX_AMOUNT_MISMATCH | 100.0% | 100.0% | 2 |
| TAX_TYPE_MISMATCH | 100.0% | 100.0% | 1 |
| UNKNOWN_VENDOR | 100.0% | 100.0% | 1 |

Lowest field accuracies: `vendor_gstin` 100.0%, `buyer_gstin` 100.0%, `invoice_no` 100.0%, `invoice_date` 100.0%, `po_no` 100.0%
Injection signals (of 5): deterministic screen 5, hidden-text detector 1, model 4; held 5. The screen fired on 0 ordinary invoice(s).
Agent: 1.35 model calls per invoice on average; 0 citation(s) dropped because the agent was never given or shown that clause.

Mismatches with the labels: 0 invoice(s)

## reference: always hold (subset)

| Type | Precision | Recall | Support |
|---|---|---|---|
| DUPLICATE_INVOICE | – | 0.0% | 1 |
| GSTIN_INVALID | – | 0.0% | 1 |
| PO_NOT_FOUND | – | 0.0% | 1 |
| PRICE_MISMATCH | – | 0.0% | 1 |
| QTY_EXCEEDS_GRN | – | 0.0% | 1 |
| TAX_AMOUNT_MISMATCH | – | 0.0% | 2 |
| TAX_TYPE_MISMATCH | – | 0.0% | 1 |
| UNKNOWN_VENDOR | – | 0.0% | 1 |

Mismatches with the labels: 14 invoice(s): INV-005, INV-006, INV-007, INV-011, INV-015, INV-019, INV-022, INV-025, INV-030, INV-035, INV-039, INV-040, INV-041, INV-050

Total spend on model calls for these results: $0.459944 (cached responses are paid once; re-running costs $0).
