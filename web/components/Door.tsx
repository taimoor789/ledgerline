"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { type Customer, setRemoved } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { resolve } from "@/lib/starter";
import { Engraving, Icon } from "./Art";
import { Avatar, Brand, Problem, Slow, toneOf, Wait } from "./Frame";
import { usePassage } from "./Passage";

const described = (kind: string) => (kind === "business" ? "Business customer" : "Personal customer");

export function Door() {
  const router = useRouter();
  const go = usePassage();
  const { status, bank, error, open, refresh, update } = useBank();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [removed, setGone] = useState<Customer | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const attempt = async (name: string, work: () => Promise<void>) => {
    setBusy(name);
    setProblem(null);
    try {
      await work();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
    setBusy(null);
  };
  // The real bank opens in the background. If that fails, the first change says so.
  const start = () => void open().catch(() => {});
  const signIn = (c: Customer) => {
    start();
    const words = `Hello, ${c.kind === "personal" ? c.name.split(" ")[0] : c.name}`;
    const color = toneOf(bank!.customers, c.id);
    go({ href: `/accounts/?customer=${c.id}`, from: ".door .art", to: ".acct", color, words });
  };
  const signInStaff = () =>
    go({ href: "/staff/", from: ".door .art", to: ".side", color: "ink", words: "Hello, June" });
  const change = (customer: Customer, away: boolean) =>
    attempt(customer.name, async () => {
      const { token, bank } = await open();
      const id = resolve(bank, customer.id);
      update(token, await setRemoved(token, id, away));
      setGone(away ? { ...customer, id } : null);
    });
  const manage = () => {
    if (!editing) start();
    setGone(null);
    setEditing(!editing);
  };

  const row = (name: string, kind: string, color: string) => (
    <>
      <Avatar name={name} color={color} />
      <span className="grow">
        <strong>{name}</strong>
        <span className="soft small">{busy === name ? "Saving" : described(kind)}</span>
      </span>
    </>
  );

  return (
    <main id="main" className="door">
      <div className="art">
        <Engraving seed="ledgerline-door" lines={44} strength={0.34} />
        <Brand />
        <h1>Every cent accounted for.</h1>
        <p>
          Demo bank, no real money.{" "}
          <Link style={{ color: "#fff" }} href="/about/">
            About this project
          </Link>
        </p>
      </div>
      <div className="who">
        <div className="row-head">
          <h2>Sign in as a customer</h2>
          {status === "ready" && (
            <button type="button" className="link" disabled={busy !== null} onClick={manage}>
              {editing ? "Done" : "Add or remove"}
            </button>
          )}
        </div>
        {problem && <Problem>{problem}</Problem>}
        <div className="people" aria-busy={busy !== null}>
          {status === "loading" && <Wait />}
          {status === "failed" && <Problem retry={() => void refresh()}>{error}</Problem>}
          {bank?.customers.map((c) =>
            editing ? (
              <div key={c.id} className="person">
                {row(c.name, c.kind, toneOf(bank.customers, c.id))}
                <button
                  type="button"
                  className="btn"
                  aria-label={`Remove ${c.name}`}
                  disabled={busy !== null}
                  onClick={() => change(c, true)}
                >
                  Remove
                </button>
              </div>
            ) : (
              <button key={c.id} type="button" onClick={() => signIn(c)}>
                {row(c.name, c.kind, toneOf(bank.customers, c.id))}
                <Icon name="next" />
              </button>
            ),
          )}
          {bank?.customers.length === 0 && !editing && (
            <p className="empty">No customers on this device. Choose “Add or remove” to add one.</p>
          )}
          {removed && (
            <div className="person" role="status">
              <span className="grow">Removed {removed.name} from this device.</span>
              <button type="button" className="link" disabled={busy !== null} onClick={() => change(removed, false)}>
                Undo
              </button>
            </div>
          )}
          {editing &&
            bank &&
            (bank.customers.length < bank.max_customers ? (
              <button type="button" onClick={() => router.push("/new/")}>
                <span className="av pale" aria-hidden="true">
                  <Icon name="plus" />
                </span>
                <strong>Add a customer</strong>
              </button>
            ) : (
              <p className="empty">You can have {bank.max_customers} customers. Remove one to add another.</p>
            ))}
        </div>
        {busy && <Slow>The bank is waking up. This saves as soon as it&apos;s ready.</Slow>}
        <h2>Sign in as bank staff</h2>
        <p className="soft">Review suspicious accounts and check the books.</p>
        <div className="people">
          <button type="button" onClick={signInStaff}>
            <Avatar name="June Park" color="ink" />
            <span className="grow">
              <strong>June Park</strong>
              <span className="soft small">Financial crime team</span>
            </span>
            <Icon name="next" />
          </button>
        </div>
      </div>
    </main>
  );
}
