import type { ReconResult, Status } from "./api";
import { money } from "./format";

export const FINE: Status[] = ["matched", "in_transit"];

export const PROBLEMS: Record<Status, string> = {
  matched: "Matches",
  in_transit: "On its way",
  missing: "Missing from their statement",
  duplicated: "Listed twice",
  amount_off: "Amounts differ",
  date_shifted: "Arrived late",
  unknown_party: "Unknown account",
  unexplained: "Missing from our records",
};

// Who the payment was with. Statement lines look like "WIRE OUT A/C 0123-80AB12CD0".
export function party(r: ReconResult): string {
  if (r.party) return r.party;
  const number = /-([0-9A-F]{9})$/.exec(r.description ?? "")?.[1];
  return number ? `Account ending ${number.slice(-4)}` : "Name not given";
}

export function method(r: ReconResult): string | null {
  const found = /^(.+?) (IN|OUT)\b/.exec(r.description ?? "");
  if (!found) return null;
  const how = found[1] === "ACH" ? "ACH" : found[1].charAt(0) + found[1].slice(1).toLowerCase();
  return `${how} ${found[2].toLowerCase()}`;
}

export function advice(r: ReconResult, currency: string): string {
  switch (r.status) {
    case "amount_off": {
      // Money out is negative, so compare sizes.
      const gap = Math.abs(r.bank_amount ?? 0) - Math.abs(r.ledger_amount ?? 0);
      return `They show ${money(Math.abs(gap), currency)} ${gap > 0 ? "more" : "less"} than we recorded. Check the original payment, then correct whichever side is wrong.`;
    }
    case "duplicated":
      return "It's on their statement twice and in our records once. Ask them to remove the extra one.";
    case "missing":
      return "We recorded this payment, but they don't list it. Find out if it went through.";
    case "date_shifted":
      return `It reached them ${r.days_late} days after we recorded it. The amount is right, so there's nothing to fix.`;
    case "unknown_party":
      return "They list a payment with an account we don't recognize. Ask them what it was.";
    case "unexplained":
      return "They list this payment, but we never recorded it. Find out where it came from.";
    default:
      return "";
  }
}
