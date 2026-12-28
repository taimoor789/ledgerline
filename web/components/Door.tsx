"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { type Customer, setRemoved } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { Engraving, Icon } from "./Art";
import { Avatar, Brand, Problem, tone, Wait } from "./Frame";

// Shown before this browser has a bank of its own. The API opens each bank with these three.
const STARTERS = [
  { name: "Maya Okafor", kind: "personal" },
  { name: "Tomás Reyes", kind: "personal" },
  { name: "Northgate Cycles", kind: "business" },
] as const;

const described = (kind: string) => (kind === "business" ? "Business customer" : "Personal customer");

export function Door() {
  const router = useRouter();
  const { status, bank, token, error, open, refresh, update } = useBank();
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
  const signIn = (name: string) =>
    attempt(name, async () => {
      const made = await open();
      router.push(`/accounts/?customer=${made.bank.customers.find((c) => c.name === name)!.id}`);
    });
  const change = (customer: Customer, away: boolean) =>
    attempt(customer.name, async () => {
      update(await setRemoved(token!, customer.id, away));
      setGone(away ? customer : null);
    });
  const manage = () =>
    attempt("manage", async () => {
      if (!editing) await open();
      setGone(null);
      setEditing(!editing);
    });

  const row = (name: string, kind: string, color: string) => (
    <>
      <Avatar name={name} color={color} />
      <span className="grow">
        <strong>{name}</strong>
        <span className="soft small">{busy === name ? "Opening" : described(kind)}</span>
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
          {(status === "ready" || status === "none") && (
            <button type="button" className="link" disabled={busy !== null} onClick={manage}>
              {editing ? "Done" : "Add or remove"}
            </button>
          )}
        </div>
        {problem && <Problem>{problem}</Problem>}
        <div className="people" aria-busy={busy !== null}>
          {status === "loading" && <Wait />}
          {status === "failed" && <Problem retry={() => void refresh()}>{error}</Problem>}
          {status === "none" &&
            STARTERS.map((s) => (
              <button key={s.name} type="button" disabled={busy !== null} onClick={() => signIn(s.name)}>
                {row(s.name, s.kind, tone(s.name))}
                <Icon name="next" />
              </button>
            ))}
          {bank?.customers.map((c) =>
            editing ? (
              <div key={c.id} className="person">
                {row(c.name, c.kind, tone(c.name))}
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
              <button key={c.id} type="button" onClick={() => router.push(`/accounts/?customer=${c.id}`)}>
                {row(c.name, c.kind, tone(c.name))}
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
        <h2>Sign in as bank staff</h2>
        <p className="soft">Review suspicious accounts and check the books.</p>
        <div className="people">
          <button type="button" onClick={() => router.push("/staff/")}>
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
