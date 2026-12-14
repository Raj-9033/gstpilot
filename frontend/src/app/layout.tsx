import type { Metadata } from "next";
import Link from "next/link";
import { Suspense } from "react";
import { NavLink } from "@/components/NavLink";
import { ServerGate } from "@/components/ServerGate";
import "./globals.css";

export const metadata: Metadata = {
  title: "GSTPilot",
  description: "GST invoice reconciliation with cited policy clauses and human approval.",
};

const NAV = [
  { href: "/", label: "Invoices" },
  { href: "/reviews", label: "Reviews" },
  { href: "/evals", label: "Evals" },
  { href: "/ops", label: "Ops" },
  { href: "/policy", label: "Policy" },
];

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="flex min-h-full flex-col bg-slate-50 text-slate-900">
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:bg-white focus:p-2">
          Skip to content
        </a>
        <p className="bg-slate-800 px-4 py-2 text-center text-xs text-slate-100">
          Demo mode: sample invoices use cached results (no API calls). Uploads use the live API within a small daily
          budget.
        </p>
        <header className="border-b border-slate-200 bg-white">
          <nav aria-label="Main" className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
            <Link href="/" className="font-semibold tracking-tight">
              GSTPilot
            </Link>
            <ul className="flex flex-wrap gap-4 text-sm">
              {NAV.map((item) => (
                <li key={item.href}>
                  {/* usePathname is request data: the plain link is the static fallback. */}
                  <Suspense
                    fallback={
                      <Link href={item.href} className="text-slate-600 hover:text-slate-900">
                        {item.label}
                      </Link>
                    }
                  >
                    <NavLink href={item.href}>{item.label}</NavLink>
                  </Suspense>
                </li>
              ))}
            </ul>
          </nav>
        </header>
        <main id="main" className="mx-auto w-full max-w-7xl flex-1 px-4 py-6">
          <ServerGate>{children}</ServerGate>
        </main>
      </body>
    </html>
  );
}
