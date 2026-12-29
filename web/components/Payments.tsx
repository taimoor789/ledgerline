"use client";

import { Fragment, useCallback, useEffect, useState } from "react";

import { type Customer, type Direction, type Page, readPayments } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { clock, relativeDay, usd } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Avatar, Problem, Wait } from "./Frame";

export function Payments({
  customer,
  accountId,
  direction = "all",
  search = "",
  limit = 50,
  more = false,
}: {
  customer: Customer;
  accountId?: number;
  direction?: Direction;
  search?: string;
  limit?: number;
  more?: boolean;
}) {
  const { token } = useBank();
  const { status, data, error, run } = useCall<Page>();
  const [open, setOpen] = useState<number | null>(null);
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
        return before ? { ...page, items: [...before.items, ...page.items] } : page;
      }, before),
    [run, token, customer.id, accountId, direction, search, limit],
  );
  useEffect(() => {
    void load();
  }, [load]);
  if (!data) return status === "failed" ? <Problem retry={() => void load()}>{error}</Problem> : <Wait />;
  if (data.items.length === 0)
    return (
      <p className="empty">
        {search || direction !== "all"
          ? "No payments match. Try a different name or show all."
          : "No payments yet. Money you send or receive will show up here."}
      </p>
    );
  const days = data.items.map((p) => relativeDay(p.at));
  return (
    <>
      {data.items.map((p, i) => {
        const account = customer.accounts.find((a) => a.id === p.account_id);
        return (
          <Fragment key={p.id}>
            {days[i] !== days[i - 1] && <h3 className="day">{days[i]}</h3>}
            <button
              type="button"
              className="tx"
              aria-expanded={open === p.id}
              onClick={() => setOpen(open === p.id ? null : p.id)}
            >
              <Avatar name={p.name} />
              <span>
                <b>{p.name}</b>
                <span className="soft small">{p.note ?? "Payment"}</span>
              </span>
              <span className={`num ${p.amount > 0 ? "in" : ""}`}>
                <b>{usd(p.amount, true)}</b>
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
                    {account?.label}, ending {account?.last_four}
                  </dd>
                  <dt>Balance after</dt>
                  <dd>{usd(p.balance)}</dd>
                  <dt>Reference</dt>
                  <dd>LL-{p.entry_id}</dd>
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
