"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";

import { type Account, type Customer, type Direction, type Page, type Payment, readPayments } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { clock, relativeDay, usd } from "@/lib/format";
import { keepPage, lastPage } from "@/lib/saved";
import { resolve, STARTER, starterPage } from "@/lib/starter";
import { useCall } from "@/lib/useCall";
import { Avatar, ending, Problem, Wait } from "./Frame";

const same = (p: Payment) => `${Date.parse(p.at)}:${p.amount}:${p.balance}:${p.name}`;

export function Payments({
  customer,
  account,
  direction = "all",
  search = "",
  limit = 50,
  more = false,
}: {
  customer: Customer;
  account?: Account;
  direction?: Direction;
  search?: string;
  limit?: number;
  more?: boolean;
}) {
  const { bank, token, untouched } = useBank();
  const { status, data: loaded, error, run } = useCall<Page>();
  const [open, setOpen] = useState<number | null>(null);
  const accountId = account?.id;
  const kind = account?.kind;
  const plain = !search && direction === "all";
  const saveAs = `${customer.id}:${accountId ?? "all"}:${limit}`;
  // What we can show before the API answers. A starting customer's history always begins the same way.
  const first = STARTER.customers.some((c) => resolve(bank!, c.id) === customer.id);
  const instant = useMemo(
    () =>
      untouched
        ? starterPage({ customer: customer.name, kind }, { direction, search, limit })
        : token && plain
          ? (lastPage(token, saveAs) ?? (first ? starterPage({ customer: customer.name, kind }, { direction, search, limit }) : undefined))
          : undefined,
    [untouched, first, customer.name, kind, direction, search, limit, token, plain, saveAs],
  );
  const load = useCallback(
    (before?: Page) =>
      run(async (signal) => {
        const query = {
          account_id: accountId,
          direction,
          search,
          limit,
          cursor: before?.next_cursor ?? undefined,
        };
        const page = await readPayments(token!, customer.id, query, signal);
        if (plain && !before) keepPage(token!, saveAs, page);
        return before ? { ...page, items: [...before.items, ...page.items] } : page;
      }, before),
    [run, token, customer.id, accountId, direction, search, limit, plain, saveAs],
  );
  useEffect(() => {
    if (token) void load();
  }, [token, load]);
  const data = loaded ?? instant;
  if (!data) return status === "failed" ? <Problem retry={() => void load()}>{error}</Problem> : <Wait />;
  if (data.items.length === 0)
    return (
      <p className="empty">
        {search || direction !== "all"
          ? "No payments match. Try a different name or show all."
          : "No payments yet. Money you send or receive will show up here."}
      </p>
    );
  // Payments that weren't here last time slide in.
  const known = instant && plain ? new Set(instant.items.map(same)) : null;
  const newest = known && loaded ? loaded.items.findIndex((p) => known.has(same(p))) : 0;
  const days = data.items.map((p) => relativeDay(p.at));
  return (
    <>
      {data.items.map((p, i) => {
        const from = customer.accounts.find((a) => a.id === resolve(bank!, p.account_id));
        return (
          <Fragment key={p.id}>
            {days[i] !== days[i - 1] && <h3 className="day">{days[i]}</h3>}
            <button
              type="button"
              className={`tx ${i < newest ? "arrive" : ""}`}
              aria-expanded={open === p.id}
              onClick={() => setOpen(open === p.id ? null : p.id)}
            >
              <Avatar name={p.name} />
              <span>
                <b>{p.name}</b>
                <span className="soft small">{p.hold === "returned" ? "Returned to you" : (p.note ?? "Payment")}</span>
              </span>
              <span className={`num ${p.amount > 0 ? "in" : ""}`}>
                <b>{usd(p.amount, true)}</b>
                {(p.hold === "held" || p.hold === "blocked") && (
                  <span className={`tag ${p.hold === "held" ? "warn" : "bad"}`}>{p.hold === "held" ? "On hold" : "Blocked"}</span>
                )}
              </span>
            </button>
            {open === p.id && (
              <div className="more">
                <dl className="facts">
                  <dt>When</dt>
                  <dd>
                    {relativeDay(p.at)}, {clock(p.at)}
                  </dd>
                  <dt>Account</dt>
                  <dd>
                    {from?.label}, {ending(from?.last_four ?? "")}
                  </dd>
                  <dt>Balance after</dt>
                  <dd>{usd(p.balance)}</dd>
                  <dt>Reference</dt>
                  <dd>{p.entry_id ? `LL-${p.entry_id}` : "Ready in a moment"}</dd>
                </dl>
              </div>
            )}
          </Fragment>
        );
      })}
      {status === "failed" && <Problem>{error}</Problem>}
      {more && data.next_cursor && (
        <button
          type="button"
          className="btn"
          style={{ marginTop: "1rem" }}
          disabled={status === "busy"}
          onClick={() => void load(data)}
        >
          {status === "busy" ? "Loading" : "Show older payments"}
        </button>
      )}
    </>
  );
}
