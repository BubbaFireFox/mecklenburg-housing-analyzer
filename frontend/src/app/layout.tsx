import type { Metadata } from "next";
import "./globals.css";
import Tabs from "@/components/Tabs";
import Disclaimer from "@/components/Disclaimer";

export const metadata: Metadata = {
  title: "Mecklenburg Housing Analyzer",
  description:
    "Public-record housing trends and owner patterns for Mecklenburg County, NC. Aggregate-first, names masked by default.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="antialiased">
        <div className="mx-auto min-h-screen max-w-6xl px-6 py-8">
          <header className="mb-6">
            <h1 className="text-lg font-semibold text-[var(--fg)]">
              Mecklenburg Housing Analyzer
            </h1>
            <p className="mt-1 text-sm text-[var(--dim)]">
              Public-record parcel &amp; deed patterns. Aggregate-first; owner names masked by default.
            </p>
          </header>
          <Tabs />
          <main className="mt-6">{children}</main>
          <Disclaimer />
        </div>
      </body>
    </html>
  );
}
