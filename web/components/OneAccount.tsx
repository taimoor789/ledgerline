"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import type { Account, Customer, Direction } from "@/lib/api";
import { usd } from "@/lib/format";
import { Icon } from "./Art";
import { CustomerFrame, Ending, Title } from "./Frame";
import { Payments } from "./Payments";

const SHOW: [Direction, string][] = [
  ["all", "All"],
  ["in", "Money in"],
  ["out", "Money out"],
];

export function OneAccount() {
  const id = Number(useSearchParams().get("id"));
  return (
    <CustomerFrame tab="home" find={(all, real) => all.find((c) => c.accounts.some((a) => a.id === real(id)))}>
      {(customer, real) => (
        <View key={id} customer={customer} account={customer.accounts.find((a) => a.id === real(id))!} />
      )}
    </CustomerFrame>
  );
}

function View({ customer, account }: { customer: Customer; account: Account }) {
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [direction, setDirection] = useState<Direction>("all");
  useEffect(() => {
    const t = setTimeout(() => setSearch(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);
  return (
    <>
      <Link className="back" href={`/accounts/?customer=${customer.id}`}>
        <Icon name="next" />
        Accounts
      </Link>
      <div className="head">
        <div>
          <Title>{account.label}</Title>
          <p className="soft"><Ending of={account.last_four} /></p>
        </div>
        <div className="num">
          <div className="review" style={{ margin: 0 }}>
            {usd(account.balance)}
          </div>
          <span className="soft">Available now</span>
        </div>
      </div>
      <section className="panel">
        <div className="filters">
          <input
            type="text"
            aria-label="Search payments"
            placeholder="Search by name or note"
            maxLength={60}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="seg" role="group" aria-label="Show">
            {SHOW.map(([d, name]) => (
              <button key={d} type="button" aria-pressed={direction === d} onClick={() => setDirection(d)}>
                {name}
              </button>
            ))}
          </div>
        </div>
        <Payments customer={customer} account={account} direction={direction} search={search} more />
      </section>
    </>
  );
}
