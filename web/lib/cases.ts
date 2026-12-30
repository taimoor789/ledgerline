import demo from "@/data/demo.json";

export type Case = (typeof demo.cases)[number];

// The rule looks at the busiest side of an account, or of one it deals with directly.
export function reason(c: Case): string {
  const pattern = c.paid_by
    ? `was paid by ${c.paid_by} different accounts`
    : `paid ${c.paid} different accounts`;
  if (c.hub === c.holder) return pattern.charAt(0).toUpperCase() + pattern.slice(1);
  return `Deals directly with ${c.hub}, which ${pattern}`;
}

export const pattern = (c: Case) =>
  c.paid_by
    ? "Collecting money from many accounts and passing it on is a common way to hide where it came from."
    : "Splitting money across many accounts is a common way to make it hard to follow.";

export const VERDICTS = { new: "New", escalated: "Escalated", fine: "Looks fine" } as const;
export const TAGS = { new: "warn", escalated: "bad", fine: "good" } as const;
