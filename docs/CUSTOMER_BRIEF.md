# Customer brief: GST invoice verification for a mid-size manufacturer

*Discovery summary written before any code. The customer (Tunga Motors) is fictional, and the workflow is typical of Indian mid-market AP teams.*

## Who
**Priya, AP lead**, runs a team of 4 at an auto-components maker in Karnataka. About 2,500 vendor invoices a month from ~180 vendors in 9 states. They arrive as PDFs by email, in every layout imaginable. Her team keys them into the ERP and checks them before payment.

**Sanjay, Finance Controller**, owns the AP policy, signs off anything above ₹5 lakh, and answers to auditors.

## Pain
- **Manual checks are slow and inconsistent.** For each invoice someone compares GSTINs, tax type, tax amounts, rates and quantities against the PO and the GRN. It takes 6–10 minutes per invoice. Month-end backlogs delay vendor payments.
- **GST errors cost money.** Input tax credit is lost on invoices with an invalid GSTIN or the wrong tax type (CGST+SGST instead of IGST). These are found months later at GSTR-2B reconciliation, when the vendor has already been paid.
- **Overbilling slips through:** prices above the PO and quantities above what was received.
- **Duplicates** get paid twice when a vendor re-sends an invoice.
- **Explaining holds** to vendors and auditors means digging out the policy clause each time.

## What success looks like
| Metric | Today | Target |
|---|---|---|
| Analyst time per clean invoice | 6–10 min | < 1 min (review only) |
| GST and 3-way-match errors caught before payment | partial, by sampling | every rule checked on every invoice |
| Every hold explained with the policy clause | rarely | always |
| Invoices approved without a person while a finding was open | n/a | **zero** |
| Processing cost per invoice | analyst time | a few US cents of model usage, measured |

## Constraints
- **Data privacy.** Vendor invoices contain commercial terms. Send the model only the invoice being processed and retain nothing at the provider. Keep everything else, including the PO/GRN data and audit trail, in our own database.
- **Cost.** Model cost is measured and capped per invoice and per day, and is shown next to the result.
- **Human control.** The model reads documents and explains. It never makes the final decision. Deterministic checks decide which findings exist. A person approves anything with a finding, a low-confidence field or a value above ₹5 lakh (policy AP-4).
- **Auditability.** Every step is logged: what was extracted, which checks ran, the recommendation, who decided, and the reason for any override (AP-7).
- **Security.** Vendor documents are untrusted input. Text inside an invoice must never be able to change a decision (AP-6.3).

## Out of scope for the pilot
ERP posting, payment runs, GSTR-2B reconciliation, OCR of scanned or handwritten invoices, vendor onboarding.

## Pilot plan
Run on 50 representative invoices with known answers, including planted errors of each type and one manipulated document. Report field accuracy, error detection precision and recall, cost and latency, and compare against a single-prompt "ask the model" baseline. Go or no-go with Sanjay on those numbers.
