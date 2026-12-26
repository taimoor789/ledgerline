// Amounts are whole numbers of the smallest unit. Placing the point as text avoids float rounding.
const PLACES: Record<string, number> = { BTC: 8 };

export function group(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function money(minor: number, currency: string): string {
  const places = PLACES[currency] ?? 2;
  const digits = String(Math.abs(minor)).padStart(places + 1, "0");
  const sign = minor < 0 ? "−" : "";
  return `${sign}${group(digits.slice(0, -places))}.${digits.slice(-places)} ${currency}`;
}

export function cell(value: unknown): string {
  if (value === null || value === undefined) return "none";
  if (typeof value === "number") return group(String(value));
  return String(value);
}

// One account number can hold several currencies, each its own account here. Say which only then.
export function labels(
  nodes: { account_id: number; name: string; currency: string }[],
): Map<number, string> {
  const number = (name: string) => name.split(":")[1] ?? name;
  const seen = new Map<string, number>();
  for (const n of nodes) seen.set(n.name, (seen.get(n.name) ?? 0) + 1);
  return new Map(
    nodes.map((n) => [
      n.account_id,
      seen.get(n.name)! > 1 ? `${number(n.name)} ${n.currency}` : number(n.name),
    ]),
  );
}

// Reports refer to accounts by internal id; people see account numbers. Skips anything that is
// part of an amount.
export function nameAccounts(text: string, names: Map<number, string>): string {
  return text.replace(/(?<![\d.,])\d{4,}(?![\d]|[.,]\d)/g, (id) => names.get(Number(id)) ?? id);
}

export function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}
