import type { Metadata } from "next";
import { Suspense } from "react";

import { CaseView } from "@/components/CaseView";

export const metadata: Metadata = { title: "Case" };

export default function Page() {
  return (
    <Suspense>
      <CaseView />
    </Suspense>
  );
}
