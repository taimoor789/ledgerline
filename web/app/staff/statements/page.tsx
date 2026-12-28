import type { Metadata } from "next";

import { Statements } from "@/components/Statements";

export const metadata: Metadata = { title: "Statement check" };

export default function Page() {
  return <Statements />;
}
