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

export type Shown = { id: number; column: number; row: number; stands: number[] };

// The part worth drawing: up to two steps each way, the most connected accounts in each column, and
// one box for the rest of that column. A box with several accounts has a negative id.
export function overview(
  start: number,
  edges: Edge[],
  ranking: number[],
  most = 5,
): { nodes: Shown[]; links: Link[]; drawnAs: Map<number, number> } {
  const all = layout(start, edges);
  const near = all.nodes.filter((n) => Math.abs(n.column) <= 2);
  const rank = (id: number) => (ranking.includes(id) ? ranking.indexOf(id) : Infinity);
  const busy = (id: number) =>
    all.links.reduce((n, l) => n + (l.from === id || l.to === id ? l.payments : 0), 0);
  const drawnAs = new Map<number, number>();
  const nodes: Shown[] = [];
  for (const column of [-2, -1, 0, 1, 2]) {
    const ids = near
      .filter((n) => n.column === column)
      .map((n) => n.id)
      .sort((a, b) => rank(a) - rank(b) || busy(b) - busy(a) || a - b);
    const own = ids.length <= most ? ids : ids.slice(0, most - 1);
    const rest = ids.slice(own.length);
    own.forEach((id, row) => nodes.push({ id, column, row, stands: [id] }));
    if (rest.length) nodes.push({ id: -10 - column, column, row: own.length, stands: rest });
  }
  for (const n of nodes) for (const id of n.stands) drawnAs.set(id, n.id);
  const columnOf = new Map(nodes.map((n) => [n.id, n.column]));
  const links = new Map<string, Link>();
  for (const l of all.links) {
    const from = drawnAs.get(l.from);
    const to = drawnAs.get(l.to);
    if (from === undefined || to === undefined) continue;
    // Only steps to the next column on: the rest would cross the whole picture.
    if (columnOf.get(to)! - columnOf.get(from)! !== 1) continue;
    const key = `${from}>${to}`;
    const link = links.get(key) ?? { from, to, payments: 0, totals: {} };
    link.payments += l.payments;
    for (const [c, minor] of Object.entries(l.totals)) link.totals[c] = (link.totals[c] ?? 0) + minor;
    links.set(key, link);
  }
  return { nodes, links: [...links.values()], drawnAs };
}

export type Moment = { at: number; link: string };

// Every drawn payment in the order it happened, with its time as a share (0 to 1) of the period.
export function moments(edges: Edge[], links: Link[], drawnAs: Map<number, number>, until: string, days: number): Moment[] {
  const drawn = new Set(links.map((l) => `${l.from}>${l.to}`));
  const length = days * 86_400_000;
  const start = Date.parse(until) - length;
  return edges
    .map((e) => ({
      at: (Date.parse(e.occurred_at) - start) / length,
      link: `${drawnAs.get(e.from_account_id)}>${drawnAs.get(e.to_account_id)}`,
    }))
    .filter((m) => drawn.has(m.link))
    .sort((a, b) => a.at - b.at);
}
