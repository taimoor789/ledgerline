"use client";

import { useRouter } from "next/navigation";

import { useBank } from "@/lib/bank";

export function StartOver() {
  const router = useRouter();
  const { status, startOver } = useBank();
  if (status === "none" || status === "loading") return null;
  return (
    <p style={{ marginTop: "1rem" }}>
      <button
        type="button"
        className="link"
        onClick={() => {
          if (!confirm("Start over? You'll lose the customers, payments and decisions you added.")) return;
          startOver();
          router.push("/");
        }}
      >
        Start over with the original customers
      </button>
    </p>
  );
}
