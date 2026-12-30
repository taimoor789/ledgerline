"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useRef, useState } from "react";

import { ApiError, type Customer, pay } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { parseCents, usd } from "@/lib/format";
import { resolve } from "@/lib/starter";
import { Amount } from "./Amount";
import { Engraving } from "./Art";
import { Avatar, CustomerFrame, ending, Problem, Slow, Title } from "./Frame";
import { usePassage } from "./Passage";

export function Send() {
  const query = useSearchParams();
  const id = Number(query.get("customer"));
  const to = Number(query.get("to")) || null;
  return (
    <CustomerFrame tab="send" find={(all, real) => all.find((c) => c.id === real(id))}>
      {(customer) => <Steps key={`${id}:${to}`} customer={customer} first={to} />}
    </CustomerFrame>
  );
}

type Step = { name: "form" } | { name: "review"; key: string } | { name: "done"; reference: number; held: boolean };

function Steps({ customer, first }: { customer: Customer; first: number | null }) {
  const { bank, open, refresh } = useBank();
  const go = usePassage();
  const [pickedFrom, setFrom] = useState(customer.accounts[0].id);
  const [pickedTo, setTo] = useState<number | null>(first);
  // The real bank can arrive while someone is filling this in.
  const from = resolve(bank!, pickedFrom);
  const to = pickedTo && resolve(bank!, pickedTo);
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const [checked, setChecked] = useState(false);
  const [step, setStep] = useState<Step>({ name: "form" });
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const toField = useRef<HTMLSelectElement>(null);
  const amountField = useRef<HTMLInputElement>(null);

  const source = customer.accounts.find((a) => a.id === from) ?? customer.accounts[0];
  const own = customer.accounts.filter((a) => a.id !== source.id);
  const people = [
    ...bank!.customers
      .filter((c) => c.id !== customer.id)
      .map((c) => ({ id: c.accounts[0].id, name: c.name, last_four: c.accounts[0].last_four })),
    ...bank!.payees,
  ];
  const target = own.find((a) => a.id === to)?.label ?? people.find((p) => p.id === to)?.name;
  const cents = parseCents(amount);
  const toError = target ? null : "Choose who to pay.";
  const amountError = !amount.trim()
    ? "Enter an amount."
    : cents === null
      ? "Enter an amount like 25 or 25.50."
      : cents === 0
        ? "Enter more than $0.00."
        : cents > source.balance
          ? `That's more than the ${usd(source.balance)} in this account.`
          : null;
  const summary = (
    <>
      <dt>From</dt>
      <dd>
        {source.label}, {ending(source.last_four)}
      </dd>
    </>
  );

  if (step.name === "done")
    return (
      <div className="narrow">
        <div className="done">
          <Engraving seed={`sent${step.reference}`} lines={30} strength={0.4} />
          <div className={`travel ${step.held ? "held" : ""}`} aria-hidden="true">
            <Avatar name={customer.name} color="on" />
            <span className="path">
              <span className="coin">{usd(cents!)}</span>
            </span>
            <Avatar name={target ?? ""} color="on" />
          </div>
          <Title>{step.held ? `On hold for ${target}` : `Sent to ${target}`}</Title>
          <div className="review">{usd(cents!)}</div>
        </div>
        {step.held && (
          <p style={{ marginBottom: "1.25rem" }}>
            We check payments of {usd(bank!.hold_from)} or more before they go through. The money has left your
            account, and {target} gets it once our staff approve it.
          </p>
        )}
        <section className="panel">
          <dl className="facts">
            {summary}
            <dt>New balance</dt>
            <dd>
              <Amount name={`${customer.name}:${source.kind}`} cents={source.balance} />
            </dd>
            {note.trim() && (
              <>
                <dt>Note</dt>
                <dd>{note.trim()}</dd>
              </>
            )}
            <dt>Reference</dt>
            <dd>LL-{step.reference}</dd>
          </dl>
        </section>
        <div className="actions" style={{ marginTop: "1.25rem" }}>
          <Link className="btn main" href={`/accounts/?customer=${customer.id}`}>
            Back to accounts
          </Link>
          <button
            type="button"
            className="btn"
            onClick={() => {
              setTo(null);
              setAmount("");
              setNote("");
              setChecked(false);
              setStep({ name: "form" });
            }}
          >
            Send another
          </button>
          {step.held && (
            <button
              type="button"
              className="btn"
              onClick={() => go({ href: "/staff/", from: ".done", to: ".side", color: "ink", words: "Hello, June" })}
            >
              Review it as June
            </button>
          )}
        </div>
      </div>
    );

  if (step.name === "review") {
    const willHold = cents! >= bank!.hold_from && !own.some((a) => a.id === to);
    const confirm = async () => {
      setBusy(true);
      setProblem(null);
      try {
        const { token, bank: real } = await open();
        const body = {
          from_account_id: resolve(real, source.id),
          to_account_id: resolve(real, to!),
          amount: cents!,
          note: note.trim() || null,
        };
        // The key stays the same if the reply gets lost, so trying again can't pay twice.
        const sent = await pay(token, step.key, body);
        await refresh();
        setStep({ name: "done", reference: sent.entry_id, held: sent.held });
      } catch (e) {
        if (e instanceof ApiError && e.code === "insufficient_funds") {
          // Spent somewhere else since this page loaded: go back and show the new balance.
          await refresh();
          setChecked(true);
          setStep({ name: "form" });
        } else setProblem(e instanceof Error ? e.message : String(e));
      }
      setBusy(false);
    };
    return (
      <div className="narrow" key="review">
        <Title>Check the details</Title>
        <section className="panel" style={{ marginTop: "1.25rem" }}>
          <div className="review">{usd(cents!)}</div>
          <dl className="facts">
            <dt>To</dt>
            <dd>{target}</dd>
            {summary}
            <dt>Balance after</dt>
            <dd>{usd(source.balance - cents!)}</dd>
            {note.trim() && (
              <>
                <dt>Note</dt>
                <dd>{note.trim()}</dd>
              </>
            )}
          </dl>
        </section>
        {willHold && <p style={{ marginTop: "1rem" }}>Our staff check payments this large first, so it won&apos;t arrive right away.</p>}
        {busy && <Slow>The bank is waking up. Your payment goes through as soon as it&apos;s ready.</Slow>}
        {problem && <Problem>{problem}</Problem>}
        <div className="actions" style={{ marginTop: "1.25rem" }}>
          <button type="button" className="btn main" disabled={busy} onClick={() => void confirm()}>
            {busy ? "Sending" : `Send ${usd(cents!)}`}
          </button>
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => {
              setProblem(null);
              setStep({ name: "form" });
            }}
          >
            Change details
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="narrow" key="form">
      <Title>Send money</Title>
      <form
        className="panel"
        style={{ marginTop: "1.25rem" }}
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          setChecked(true);
          if (toError) toField.current?.focus();
          else if (amountError) amountField.current?.focus();
          else setStep({ name: "review", key: crypto.randomUUID() });
        }}
      >
        <div className="field">
          <label htmlFor="from">From</label>
          <select id="from" value={source.id} onChange={(e) => setFrom(Number(e.target.value))}>
            {customer.accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} ({usd(a.balance)})
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="to">To</label>
          <select
            ref={toField}
            id="to"
            value={target ? to! : ""}
            aria-invalid={(checked && toError !== null) || undefined}
            aria-describedby={checked && toError ? "to-error" : undefined}
            onChange={(e) => setTo(Number(e.target.value) || null)}
          >
            <option value="">Choose who to pay</option>
            {own.length > 0 && (
              <optgroup label="Your accounts">
                {own.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.label}
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="People and businesses">
              {people.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}, {ending(p.last_four)}
                </option>
              ))}
            </optgroup>
          </select>
          {checked && toError && (
            <span className="err" id="to-error">
              {toError}
            </span>
          )}
        </div>
        <div className="field">
          <label htmlFor="amount">Amount</label>
          <div className="money">
            <span aria-hidden="true">$</span>
            <input
              ref={amountField}
              type="text"
              id="amount"
              inputMode="decimal"
              autoComplete="off"
              placeholder="0.00"
              value={amount}
              aria-invalid={(checked && amountError !== null) || undefined}
              aria-describedby={checked && amountError ? "amount-error" : undefined}
              onChange={(e) => setAmount(e.target.value)}
            />
          </div>
          {checked && amountError && (
            <span className="err" id="amount-error">
              {amountError}
            </span>
          )}
        </div>
        <div className="field">
          <label htmlFor="note">Note (optional)</label>
          <input type="text" id="note" maxLength={60} value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        <button className="btn main">Continue</button>
      </form>
    </div>
  );
}
