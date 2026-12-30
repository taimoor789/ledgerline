import type { Bank, Direction, Page } from "./api";
import starter from "../data/starter.json" with { type: "json" };

// Every visitor's bank opens with the same customers, so they show at once while the API opens it.
// Their ids are negative until then. A Python test keeps this file equal to a real new bank.
export const STARTER = starter.bank as Bank;

const accountsOf = (bank: Bank) =>
  bank.customers.flatMap((c) => c.accounts.map((a) => ({ id: a.id, key: `${c.name}:${a.kind}` })));

// The real id behind a starter one, so links made before the bank opened keep working.
export function resolve(bank: Bank, id: number): number {
  if (id >= 0 || bank === STARTER) return id;
  for (const list of [
    (b: Bank) => b.customers.map((c) => ({ id: c.id, key: c.name })),
    accountsOf,
    (b: Bank) => b.payees.map((p) => ({ id: p.id, key: p.name })),
  ]) {
    const key = list(STARTER).find((x) => x.id === id)?.key;
    if (key) return list(bank).find((x) => x.key === key)?.id ?? id;
  }
  return id;
}

export function starterPage(
  names: { customer: string; kind?: string },
  { direction, search, limit }: { direction: Direction; search: string; limit: number },
  now = new Date(),
): Page {
  const customer = STARTER.customers.find((c) => c.name === names.customer);
  const ids = customer?.accounts.filter((a) => !names.kind || a.kind === names.kind).map((a) => a.id) ?? [];
  const items = starter.payments
    .filter((p) => ids.includes(p.account_id))
    .filter((p) => direction === "all" || (direction === "in") === p.amount > 0)
    .filter((p) => `${p.name} ${p.note}`.toLowerCase().includes(search.toLowerCase()))
    .map(({ days_ago, time, ...p }) => {
      const [hours, minutes] = time.split(":").map(Number);
      const at = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - days_ago, hours, minutes);
      return { ...p, at: new Date(at).toISOString() };
    });
  return { items: items.slice(0, limit), next_cursor: null };
}
