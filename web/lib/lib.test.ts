import assert from "node:assert/strict";
import { test } from "node:test";

import type { Edge } from "./api.ts";
import { cell, initials, labels, money, nameAccounts, parseCents, relativeDay, table, usd } from "./format.ts";
import { layout, moments, overview } from "./graph.ts";
import { resolve, STARTER, starterPage } from "./starter.ts";
import { tones } from "./tone.ts";

const pay = (from: number, to: number, sent = 100): Edge => ({
  depth: 1,
  entry_id: from * 1000 + to,
  occurred_at: "2022-09-01T00:00:00Z",
  from_account_id: from,
  to_account_id: to,
  sent_minor: sent,
  sent_currency: "USD",
  payment_format: "ACH",
});

test("money keeps every digit", () => {
  assert.equal(money(5, "USD"), "0.05 USD");
  assert.equal(money(-123456789, "EUR"), "−1,234,567.89 EUR");
  assert.equal(money(9007199254740991, "USD"), "90,071,992,547,409.91 USD");
  assert.equal(money(1, "BTC"), "0.00000001 BTC");
});

test("table cells", () => {
  assert.equal(cell(1234567), "1,234,567");
  assert.equal(cell(null), "None");
  assert.equal(cell("0.50"), "0.50");
});

test("dollars", () => {
  assert.equal(usd(328417), "$3,284.17");
  assert.equal(usd(-5), "−$0.05");
  assert.equal(usd(5, true), "+$0.05");
});

test("typed amounts", () => {
  for (const [text, cents] of [
    ["25", 2500], ["$1,250.5", 125050], ["0.07", 7], [" 19.99 ", 1999], ["9999999999.99", 999999999999],
    ["1.234", null], ["1,00", null], ["-5", null], ["", null], ["1e3", null], [".", null], ["12345678901", null],
  ] as const)
    assert.equal(parseCents(text), cents, text);
});

test("initials", () => {
  assert.equal(initials("Tomás Reyes"), "TR");
  assert.equal(initials("City Power & Water"), "CP");
  assert.equal(initials("42"), "?");
});

test("account ids become names, amounts don't change", () => {
  const names = new Map([[27354, "Corvane Trading"]]);
  assert.equal(
    nameAccounts("Account 27354 sent 27354.00 USD (27,354 units), then 127354. To 27354.", names),
    "Corvane Trading sent 27354.00 USD (27,354 units), then 127354. To Corvane Trading.",
  );
});

test("short account ids are named only when they can't be a count or an amount", () => {
  const names = new Map([[65, "A"], [955, "B"], [12, "C"]]);
  const same = ["paid 12 times", "955 payments", "955 different accounts", "955 USD", "955.10", "1,955", "Q955"];
  for (const text of same) assert.equal(nameAccounts(text, names), text);
  assert.equal(nameAccounts("Account 65 paid 955, and account 12.", names), "A paid B, and C.");
  assert.equal(nameAccounts("Account 955 received payments. 955 received payments.", names), "B received payments. 955 received payments.");
});

test("the currency shows only when a business has two accounts in the picture", () => {
  const node = (account_id: number, currency: string) => ({ account_id, name: `01:${account_id}`, currency });
  const got = labels([node(1, "USD"), node(2, "EUR"), node(3, "USD")], { 1: "A", 2: "A", 9: "Far" });
  assert.deepEqual([1, 2, 3, 9].map((id) => got.get(id)), ["A (USD)", "A (EUR)", "3", "Far"]);
});

test("result tables write amounts out when the currency is known", () => {
  assert.deepEqual(table(["account_id", "currency", "total_minor"], [["Corvane Trading", "USD", 150]]), {
    heads: ["Account", "Currency", "Total"],
    body: [["Corvane Trading", "USD", "1.50 USD"]],
  });
  assert.deepEqual(table(["sent_minor", "sent_currency", "received_currency"], [[150, "EUR", "USD"]]).body[0][0], "1.50 EUR");
  assert.deepEqual(table(["total_minor"], [[150]]), { heads: ["Total in smallest unit"], body: [["150"]] });
});

test("days are counted in calendar days", () => {
  const now = new Date(2026, 11, 28, 0, 30);
  assert.equal(relativeDay(new Date(2026, 11, 28, 0, 5).toISOString(), now), "Today");
  assert.equal(relativeDay(new Date(2026, 11, 27, 23, 59).toISOString(), now), "Yesterday");
  assert.equal(relativeDay(new Date(2026, 11, 1).toISOString(), now), "Dec 1");
  assert.equal(relativeDay(new Date(2025, 11, 1).toISOString(), now), "Dec 1, 2025");
});

test("the map keeps the most connected and groups the rest", () => {
  const edges = [2, 3, 4, 5, 6, 7, 8].map((id) => pay(id, 1, 100)).concat(pay(1, 9), pay(9, 10), pay(10, 11), pay(9, 1));
  const { nodes, links } = overview(1, edges, [8]);
  const payers = nodes.filter((n) => n.column === -1);
  assert.deepEqual(payers.map((n) => n.stands), [[8], [2], [3], [4], [5, 6, 7]]);
  assert.equal(nodes.some((n) => n.id === 11), false);
  const others = links.find((l) => l.from === payers[4].id)!;
  assert.deepEqual([others.to, others.payments, others.totals], [1, 3, { USD: 300 }]);
  assert.ok(links.every((l) => l.from !== l.to));
});

test("payers go left, payees right", () => {
  const { nodes } = layout(1, [pay(2, 1), pay(3, 2), pay(1, 4), pay(4, 5)]);
  const column = Object.fromEntries(nodes.map((n) => [n.id, n.column]));
  assert.deepEqual(column, { 1: 0, 2: -1, 3: -2, 4: 1, 5: 2 });
});

test("a loop back to the start still ends", () => {
  const { nodes, links } = layout(1, [pay(1, 2), pay(2, 3), pay(3, 1)]);
  assert.equal(nodes.length, 3);
  assert.equal(links.length, 3);
});

test("repeat payments are added up, and no two accounts share a place", () => {
  const { nodes, links } = layout(1, [pay(1, 2, 100), pay(1, 2, 250), pay(1, 3), pay(8, 9)]);
  assert.deepEqual(links[0], { from: 1, to: 2, payments: 2, totals: { USD: 350 } });
  assert.equal(new Set(nodes.map((n) => `${n.column}:${n.row}`)).size, nodes.length);
});

test("customers on screen never share a color", () => {
  const names = STARTER.customers.map((c) => c.name);
  for (const all of [names, [...names, "Maya Okafor", "Zoë", "Ali"], Array(6).fill("Same")])
    assert.equal(new Set(tones(all)).size, all.length);
  assert.equal(tones(Array(7).fill("Same")).length, 7);
});

test("links made before the bank opened lead to the real accounts", () => {
  let next = 500;
  const real = structuredClone(STARTER);
  for (const c of real.customers) {
    c.id = next++;
    for (const a of c.accounts) a.id = next++;
  }
  for (const p of real.payees) p.id = next++;
  const ids = (b: typeof real) => [...b.customers.flatMap((c) => [c.id, ...c.accounts.map((a) => a.id)]), ...b.payees.map((p) => p.id)];
  assert.deepEqual(ids(STARTER).map((id) => resolve(real, id)), ids(real));
  assert.deepEqual(ids(real).map((id) => resolve(real, id)), ids(real));
  assert.equal(resolve(STARTER, -1), -1);
});

test("starting payments can be filtered and searched", () => {
  const all = { direction: "all", search: "", limit: 50 } as const;
  const maya = starterPage({ customer: "Maya Okafor" }, all, new Date("2026-03-01T12:00:00Z"));
  assert.equal(maya.items[0].name, "Corner Bakery");
  assert.equal(maya.items[0].at, "2026-02-28T09:12:00.000Z");
  assert.equal(starterPage({ customer: "Maya Okafor" }, { ...all, limit: 7 }).items.length, 7);
  assert.ok(starterPage({ customer: "Maya Okafor" }, { ...all, direction: "in" }).items.every((p) => p.amount > 0));
  assert.deepEqual(starterPage({ customer: "Maya Okafor", kind: "checking" }, { ...all, search: "RENT" }).items.map((p) => p.amount), [-165000]);
});

test("playback counts every drawn payment, in order and inside the period", () => {
  const at = (day: string, from: number, to: number) => ({ ...pay(from, to), occurred_at: `2022-09-${day}T00:00:00Z` });
  const edges = [at("06", 1, 3), at("01", 2, 1), at("10", 1, 3), at("03", 3, 1)];
  const { links, drawnAs } = overview(1, edges, []);
  const got = moments(edges, links, drawnAs, "2022-09-11T00:00:00Z", 10);
  assert.deepEqual(got.map((m) => m.at), [0, 0.5, 0.9]);
  assert.equal(got.length, links.reduce((n, l) => n + l.payments, 0));
});
