// Amounts are whole numbers of the smallest unit. Placing the point as text avoids float rounding.
const PLACES: Record<string, number> = { BTC: 8 };

export function group(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function written(minor: number, places: number): string {
  const digits = String(Math.abs(minor)).padStart(places + 1, "0");
  return `${group(digits.slice(0, -places))}.${digits.slice(-places)}`;
}

export function money(minor: number, currency: string): string {
  return `${minor < 0 ? "−" : ""}${written(minor, PLACES[currency] ?? 2)} ${currency}`;
}

export function usd(cents: number, plus = false): string {
  return `${cents < 0 ? "−" : plus ? "+" : ""}$${written(cents, 2)}`;
}

// What someone typed, in cents. Null if it isn't an amount.
export function parseCents(text: string): number | null {
  const m = /^\$?(\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.(\d{1,2}))?$/.exec(text.trim());
  if (!m) return null;
  return Number(m[1].replaceAll(",", "")) * 100 + Number((m[2] ?? "").padEnd(2, "0"));
}

export function initials(name: string): string {
  const words = name.split(/\s+/).filter((w) => /^\p{L}/u.test(w));
  return (
    words
      .slice(0, 2)
      .map((w) => [...w][0])
      .join("")
      .toUpperCase() || "?"
  );
}

export function cell(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "number") return group(String(value));
  return String(value);
}

// A result table as people should see it: amounts written out, column names in words.
export function table(columns: string[], rows: unknown[][]): { heads: string[]; body: string[][] } {
  const currencies = columns.flatMap((c, i) => (c.includes("currency") ? [i] : []));
  const currencyFor = (c: string) =>
    currencies.length === 1
      ? currencies[0]
      : currencies.find((i) => c.split("_")[0] === columns[i].split("_")[0]);
  const heads = columns.map((c) => {
    const plain = currencyFor(c) === undefined ? c.replace(/_minor$/, "_in_smallest_unit") : c.replace(/_minor$/, "");
    const words = plain.replace(/_id$/, "").replaceAll("_", " ").trim();
    return words.charAt(0).toUpperCase() + words.slice(1);
  });
  const body = rows.map((r) =>
    r.map((v, i) => {
      const at = columns[i].endsWith("_minor") ? currencyFor(columns[i]) : undefined;
      return typeof v === "number" && at !== undefined && typeof r[at] === "string"
        ? money(v, r[at] as string)
        : cell(v);
    }),
  );
  return { heads, body };
}

// One business can hold several currencies, each its own account here. Say which only then.
export function labels(
  nodes: { account_id: number; name: string; currency: string }[],
  holders: Record<string, string>,
): Map<number, string> {
  const base = (id: number, name: string) => holders[id] ?? name.split(":")[1] ?? name;
  const seen = new Map<string, number>();
  for (const n of nodes) {
    const name = base(n.account_id, n.name);
    seen.set(name, (seen.get(name) ?? 0) + 1);
  }
  const named = new Map(Object.entries(holders).map(([id, name]) => [Number(id), name]));
  for (const n of nodes) {
    const name = base(n.account_id, n.name);
    named.set(n.account_id, seen.get(name)! > 1 ? `${name} (${n.currency})` : name);
  }
  return named;
}

// Reports refer to accounts by internal id; people see names. Skips amounts, and counts such as
// "12 payments". A short number needs "account" in front, since it could be anything.
export function nameAccounts(text: string, names: Map<number, string>): string {
  return text.replace(
    /(\b[Aa]ccounts? )(\d+)(?!\d|[.,:]\d|[-%]|\w)|(?<![\w.,:-])(\d{3,})(?!\d|[.,:]\d|[-%]|\w| (?:[A-Z]{3}\b|(?:\w+ )?(?:payments?|accounts?|transactions?|transfers?|days?|hours?|currenc|units?)))/g,
    (all, _account, id, bare) => names.get(Number(id ?? bare)) ?? all,
  );
}

export function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-US", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}

// "Today", "Yesterday" or a date, in the visitor's own time zone.
export function relativeDay(iso: string, now = new Date()): string {
  const midnight = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const at = new Date(iso);
  const ago = Math.round((midnight(now) - midnight(at)) / 86_400_000);
  if (ago === 0) return "Today";
  if (ago === 1) return "Yesterday";
  return at.toLocaleDateString("en-US", {
    day: "numeric",
    month: "short",
    ...(at.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  });
}

export function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
}
