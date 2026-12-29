import type { Metadata } from "next";
import { Suspense } from "react";

import { Send } from "@/components/Send";

export const metadata: Metadata = { title: "Send money" };

export default function Page() {
  return (
    <Suspense>
      <Send />
    </Suspense>
  );
}
