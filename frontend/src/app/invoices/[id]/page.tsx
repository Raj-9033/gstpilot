import { Suspense } from "react";
import { InvoiceDetail } from "@/components/InvoiceDetail";

type Props = PageProps<"/invoices/[id]">;

async function Detail({ params }: Props) {
  const { id } = await params;
  return <InvoiceDetail id={id} />;
}

// The id is request data, so it streams in behind a Suspense boundary; the shell stays static.
export default function InvoicePage(props: Props) {
  return (
    <Suspense fallback={<p className="text-sm text-slate-500">Loading…</p>}>
      <Detail {...props} />
    </Suspense>
  );
}
