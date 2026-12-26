import assert from "node:assert/strict";
import { test } from "node:test";

import type { Edge } from "./api.ts";
import { cell, labels, money, nameAccounts } from "./format.ts";
import { layout } from "./graph.ts";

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
  assert.equal(cell(null), "none");
  assert.equal(cell("0.50"), "0.50");
});

test("account ids become numbers, amounts don't change", () => {
  const names = new Map([[27354, "800240B70"]]);
  assert.equal(
    nameAccounts("Account 27354 sent 27354.00 USD (27,354 units), then 127354. Account 27354.", names),
    "Account 800240B70 sent 27354.00 USD (27,354 units), then 127354. Account 800240B70.",
  );
});

test("the currency shows only when a number repeats", () => {
  const node = (account_id: number, name: string, currency: string) => ({ account_id, name, currency });
  const got = labels([node(1, "01:A", "USD"), node(2, "01:A", "EUR"), node(3, "01:B", "USD")]);
  assert.deepEqual([...got.values()], ["A USD", "A EUR", "B"]);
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
