import type { Metadata } from "next";
import { Suspense } from "react";

import { OneAccount } from "@/components/OneAccount";

export const metadata: Metadata = { title: "Account" };

export default function Page() {
  return (
    <Suspense>
      <OneAccount />
    </Suspense>
  );
}
