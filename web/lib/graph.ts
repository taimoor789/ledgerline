import type { Edge } from "./api";

export type Node = { id: number; column: number; row: number };
export type Link = {
  from: number;
  to: number;
  payments: number;
  totals: Record<string, number>;
};

function hops(start: number, next: Map<number, Set<number>>): Map<number, number> {
  const found = new Map([[start, 0]]);
  for (const [id, hop] of found) {
    for (const other of next.get(id) ?? []) if (!found.has(other)) found.set(other, hop + 1);
  }
  return found;
}

// Money flows left to right: payers left of the start account, payees right of it.
export function layout(start: number, edges: Edge[]): { nodes: Node[]; links: Link[] } {
  const out = new Map<number, Set<number>>();
  const back = new Map<number, Set<number>>();
  const links = new Map<string, Link>();
  for (const e of edges) {
    const { from_account_id: from, to_account_id: to } = e;
    if (!out.has(from)) out.set(from, new Set());
    if (!back.has(to)) back.set(to, new Set());
    out.get(from)!.add(to);
    back.get(to)!.add(from);
    const key = `${from}>${to}`;
    const link = links.get(key) ?? { from, to, payments: 0, totals: {} };
    link.payments += 1;
    link.totals[e.sent_currency] = (link.totals[e.sent_currency] ?? 0) + e.sent_minor;
    links.set(key, link);
  }
  const after = hops(start, out);
  const before = hops(start, back);
  const ids = new Set([start, ...edges.flatMap((e) => [e.from_account_id, e.to_account_id])]);
  const columns = new Map<number, number[]>();
  for (const id of ids) {
    const right = after.get(id) ?? Infinity;
    const left = before.get(id) ?? Infinity;
    // The edge list is capped, so an account can lose its path to the start: put it at the end.
    const column = right === Infinity && left === Infinity ? 4 : right <= left ? right : -left;
    columns.set(column, [...(columns.get(column) ?? []), id]);
  }
  const nodes = [...columns].flatMap(([column, list]) =>
    list.sort((a, b) => a - b).map((id, row) => ({ id, column, row })),
  );
  return { nodes, links: [...links.values()] };
}
