import type { Metadata } from "next";

import { Reconcile } from "@/components/Reconcile";

export const metadata: Metadata = { title: "Reconcile" };

export default function Page() {
  return (
    <>
      <h1>Check the books against the bank</h1>
      <p className="lead">
        Each bank statement here was made from the ledger, then broken on purpose with missing,
        repeated, late or wrong payments. The matcher pairs up every line and names what&apos;s off.
        No AI is involved.
      </p>
      <Reconcile />
    </>
  );
}
