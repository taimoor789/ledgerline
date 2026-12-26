import type { Metadata } from "next";

import { Investigate } from "@/components/Investigate";

export const metadata: Metadata = { title: "Investigate" };

export default function Page() {
  return (
    <>
      <h1>Follow the money from one account</h1>
      <p className="lead">
        Fixed rules decide whether to flag the account and rank who looks most connected. An AI
        model then writes up what the records show. A person would make the final call.
      </p>
      <Investigate />
    </>
  );
}
