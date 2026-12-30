"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useRef, useState } from "react";

import { addSavings, ApiError, type Customer } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { resolve } from "@/lib/starter";
import { nextTone } from "@/lib/tone";
import { Amount } from "./Amount";
import { Engraving, Icon } from "./Art";
import { Avatar, CustomerFrame, Ending, Problem, Slow, Title, toneOf } from "./Frame";
import { Payments } from "./Payments";

export function Accounts() {
  const id = Number(useSearchParams().get("customer"));
  return (
    <CustomerFrame tab="home" find={(all, real) => all.find((c) => c.id === real(id))}>
      {(customer) => <Overview key={id} customer={customer} />}
    </CustomerFrame>
  );
}

function Overview({ customer }: { customer: Customer }) {
  const { bank } = useBank();
  const tone = toneOf(bank!.customers, customer.id);
  const total = customer.accounts.reduce((sum, a) => sum + a.balance, 0);
  const others = [
    ...bank!.customers.filter((c) => c.id !== customer.id).map((c) => ({ id: c.accounts[0].id, name: c.name, color: toneOf(bank!.customers, c.id) })),
    ...bank!.payees.map((p) => ({ ...p, color: "pale" })),
  ];
  return (
    <>
      <div className="head">
        <div>
          <Title>
            <Amount name={`${customer.name}:total`} cents={total} />
          </Title>
          <p className="soft">
            {customer.accounts.length > 1 ? `Total across ${customer.accounts.length} accounts` : "In your account"}
          </p>
        </div>
        <Link className="btn main" href={`/send/?customer=${customer.id}`}>
          <Icon name="send" />
          Send money
        </Link>
      </div>
      <div className="accts">
        {customer.accounts.map((a, i) => (
          <Link key={a.id} className={`acct ${i ? nextTone(tone) : tone}`} href={`/account/?id=${a.id}`}>
            <Engraving seed={`${customer.name}${a.kind}`} />
            <span>
              <strong>{a.label}</strong>
              <span className="small"><Ending of={a.last_four} /></span>
            </span>
            <span className="bal">
              <Amount name={`${customer.name}:${a.kind}`} cents={a.balance} />
            </span>
          </Link>
        ))}
        {customer.accounts.every((a) => a.kind !== "savings") && <AddSavings customer={customer} />}
      </div>
      <div className="cols">
        <section className="panel">
          <h2>Recent activity</h2>
          <Payments customer={customer} limit={7} />
        </section>
        <section className="panel">
          <h2>Pay someone</h2>
          <div className="payees">
            {others.map((o) => (
              <Link key={o.id} href={`/send/?customer=${customer.id}&to=${o.id}`}>
                <Avatar name={o.name} color={o.color} />
                <span className="cut">{o.name}</span>
              </Link>
            ))}
          </div>
        </section>
      </div>
    </>
  );
}

function AddSavings({ customer }: { customer: Customer }) {
  const { open, refresh } = useBank();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const key = useRef<string>(null);
  const add = async () => {
    setBusy(true);
    setProblem(null);
    key.current ??= crypto.randomUUID();
    try {
      const { token, bank } = await open();
      await addSavings(token, key.current, resolve(bank, customer.id));
      await refresh();
    } catch (e) {
      // Nothing came back, so it may have worked: keep the key.
      if (!(e instanceof ApiError && e.code === "offline")) key.current = null;
      setProblem(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };
  return (
    <div>
      <button type="button" className="acct add" disabled={busy} onClick={add}>
        <Icon name="plus" />
        <span>{busy ? "Opening savings" : "Add savings"}</span>
        <span className="small">Starts at $0.00</span>
      </button>
      {busy && <Slow>The bank is waking up. The account opens as soon as it&apos;s ready.</Slow>}
      {problem && <Problem>{problem}</Problem>}
    </div>
  );
}
