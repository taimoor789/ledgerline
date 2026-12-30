import type { Metadata } from "next";
import { Hanken_Grotesk } from "next/font/google";

import { PassageProvider } from "@/components/Passage";
import { BankProvider } from "@/lib/bank";
import "./globals.css";

const sans = Hanken_Grotesk({ subsets: ["latin", "latin-ext"], variable: "--sans" });

export const metadata: Metadata = {
  title: { default: "Ledgerline", template: "%s | Ledgerline" },
  description: "A demo bank you can try from both sides, as a customer and as the staff. No real money.",
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={sans.variable}>
      <body>
        <a className="skip" href="#main">
          Skip to content
        </a>
        <BankProvider>
          <PassageProvider>{children}</PassageProvider>
        </BankProvider>
      </body>
    </html>
  );
}
