import type { Metadata } from "next";

import { PlainFrame } from "@/components/Frame";
import { NewCustomer } from "@/components/NewCustomer";

export const metadata: Metadata = { title: "Add a customer" };

export default function Page() {
  return (
    <PlainFrame back="Cancel">
      <NewCustomer />
    </PlainFrame>
  );
}
