import type { Metadata } from "next";
import { IBM_Plex_Mono, IBM_Plex_Sans } from "next/font/google";

import { Nav } from "@/components/Nav";
import demo from "@/data/demo.json";
import { group } from "@/lib/format";
import "./globals.css";

const sans = IBM_Plex_Sans({ subsets: ["latin"], weight: ["400", "500", "600"], variable: "--sans" });
const mono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--mono" });

export const metadata: Metadata = {
  title: { default: "Ledgerline", template: "%s | Ledgerline" },
  description:
    "Ask a bank ledger questions in plain English, trace suspicious money, and check the books against a bank statement. Synthetic data.",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body>
        <a className="skip" href="#content">
          Skip to content
        </a>
        <Nav />
        <main id="content" className="wrap">
          {children}
        </main>
        <footer>
          <div className="wrap">
            <p>
              No real people or accounts. The {group(String(demo.payments))} payments here are a
              sample of IBM&apos;s synthetic Transactions for Anti Money Laundering dataset.
            </p>
            <p>
              This demo can only read the ledger.{" "}
              <a href="https://github.com/taimoor789/ledgerline">Source code on GitHub</a>
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
