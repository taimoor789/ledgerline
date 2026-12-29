import type { Metadata } from "next";

import { Review } from "@/components/Review";

export const metadata: Metadata = { title: "Accounts to review" };

export default function Page() {
  return <Review />;
}
