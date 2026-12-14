import type { Confidence, ConfidenceKey, ExtractedInvoice, Extraction, Finding, InvoiceLine } from "@/lib/api";
import { formatINR, formatRate } from "@/lib/format";
import { td, th } from "./ui";

type Field<K> = { key: K; label: string; confidence?: ConfidenceKey; money?: boolean };

const HEADER: Field<keyof ExtractedInvoice>[] = [
  { key: "vendor_name", label: "Vendor" },
  { key: "vendor_gstin", label: "Vendor GSTIN", confidence: "vendor_gstin" },
  { key: "buyer_gstin", label: "Buyer GSTIN", confidence: "buyer_gstin" },
  { key: "invoice_no", label: "Invoice no", confidence: "invoice_no" },
  { key: "invoice_date", label: "Invoice date", confidence: "invoice_date" },
  { key: "po_no", label: "PO no", confidence: "po_no" },
  { key: "place_of_supply", label: "Place of supply (state code)" },
];

const TOTALS: Field<keyof ExtractedInvoice>[] = [
  { key: "taxable_total", label: "Taxable value", confidence: "totals", money: true },
  { key: "cgst_total", label: "CGST", confidence: "totals", money: true },
  { key: "sgst_total", label: "SGST", confidence: "totals", money: true },
  { key: "igst_total", label: "IGST", confidence: "totals", money: true },
  { key: "grand_total", label: "Grand total", confidence: "totals", money: true },
];

const LINE: Field<keyof InvoiceLine>[] = [
  { key: "description", label: "Description" },
  { key: "hsn", label: "HSN" },
  { key: "qty", label: "Qty" },
  { key: "rate", label: "Rate", money: true },
  { key: "taxable_value", label: "Taxable", money: true },
  { key: "gst_rate", label: "GST %" },
  { key: "cgst", label: "CGST", money: true },
  { key: "sgst", label: "SGST", money: true },
  { key: "igst", label: "IGST", money: true },
];

/** Field paths a finding marks: `lines[i].tax` covers the line's tax heads, `tax_type` the tax totals. */
function targets(field: string): string[] {
  const lineTax = field.match(/^(lines\[\d+\])\.tax$/);
  if (lineTax) return ["cgst", "sgst", "igst"].map((k) => `${lineTax[1]}.${k}`);
  if (field === "tax_type") return ["cgst_total", "sgst_total", "igst_total"];
  return [field];
}

/** Text + icon, never colour alone. */
function Flags({ confidence, failing, notFound }: { confidence?: Confidence; failing: Finding[]; notFound?: boolean }) {
  return (
    <>
      {notFound && (
        <span className="ml-2 inline-flex items-center gap-1 rounded bg-red-100 px-1.5 text-xs font-medium text-red-900">
          <span aria-hidden>✕</span> Not found in the document
        </span>
      )}
      {failing.map((f, i) => (
        <span key={`${f.code}-${i}`} className="ml-2 inline-flex items-center gap-1 rounded bg-red-100 px-1.5 text-xs font-medium text-red-900">
          <span aria-hidden>✕</span> Fails {f.code}
        </span>
      ))}
      {(confidence === "low" || confidence === "medium") && (
        <span
          className={`ml-2 inline-flex items-center gap-1 rounded px-1.5 text-xs font-medium ${
            confidence === "low" ? "bg-amber-100 text-amber-900" : "bg-yellow-50 text-yellow-900"
          }`}
        >
          <span aria-hidden>!</span> {confidence === "low" ? "Low" : "Medium"} confidence
        </span>
      )}
    </>
  );
}

const rowTone = (confidence: Confidence | undefined, failing: Finding[], notFound: boolean) =>
  failing.length || notFound ? "bg-red-50" : confidence === "low" || confidence === "medium" ? "bg-amber-50" : "";

/** `findings` are the failing ones only; info-severity findings are not passed in. */
export function ExtractedFields({ extraction, findings }: { extraction: Extraction; findings: Finding[] }) {
  const { invoice, confidence } = extraction;
  const failingAt = (path: string) => findings.filter((f) => targets(f.field).includes(path));
  const ungrounded = new Set(extraction.ungrounded ?? []);
  // The `totals` grounding key refers to the grand total only, not every tax total.
  const isUngrounded = (key: string, ck?: ConfidenceKey) =>
    !!ck && ungrounded.has(ck) && (ck !== "totals" || key === "grand_total");

  const fieldList = (fields: Field<keyof ExtractedInvoice>[]) => (
    <dl className="divide-y divide-slate-100 text-sm">
      {fields.map(({ key, label, confidence: ck, money }) => {
        const conf = ck && confidence[ck];
        const failing = failingAt(key);
        const value = invoice[key] as string | null;
        const notFound = isUngrounded(key, ck);
        return (
          <div key={key} className={`grid grid-cols-1 gap-x-2 sm:grid-cols-[11rem_1fr] px-2 py-1.5 ${rowTone(conf, failing, notFound)}`}>
            <dt className="text-slate-600">{label}</dt>
            <dd className="break-words">
              <span className={money ? "tabular-nums" : key === "vendor_name" ? "" : "font-mono text-xs"}>{money ? formatINR(value) : value || "—"}</span>
              <Flags confidence={conf} failing={failing} notFound={notFound} />
            </dd>
          </div>
        );
      })}
    </dl>
  );

  const lineConf = confidence.line_items;
  return (
    <div className="space-y-4">
      {fieldList(HEADER)}

      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="mb-1 text-left text-xs font-semibold uppercase tracking-wide text-slate-600">
            Line items
            <Flags confidence={lineConf} failing={[]} notFound={ungrounded.has("line_items")} />
          </caption>
          <thead className="border-b border-slate-200">
            <tr>
              <th className={th}>#</th>
              {LINE.map((c) => (
                <th key={c.key} className={`${th} ${c.money ? "text-right" : ""}`}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {invoice.lines.map((line, i) => (
              <tr key={i} className={failingAt(`lines[${i}]`).length ? "bg-red-50" : ""}>
                <td className={td}>
                  {i + 1}
                  <Flags failing={failingAt(`lines[${i}]`)} />
                </td>
                {LINE.map(({ key, money }) => {
                  const failing = failingAt(`lines[${i}].${key}`);
                  return (
                    <td key={key} className={`${td} ${money ? "text-right tabular-nums" : ""} ${failing.length ? "bg-red-50" : ""}`}>
                      {key === "rate" ? formatRate(line.rate) : money ? formatINR(line[key]) : line[key]}
                      {line.unit && key === "qty" && ` ${line.unit}`}
                      <Flags failing={failing} />
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {fieldList(TOTALS)}
    </div>
  );
}
