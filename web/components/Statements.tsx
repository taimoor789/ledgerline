"use client";

import { useCallback, useEffect, useState } from "react";

import demo from "@/data/demo.json";
import { type Reconciliation, reconciliation, type ReconResult } from "@/lib/api";
import { day, money } from "@/lib/format";
import { advice, FINE, method, party, PROBLEMS } from "@/lib/statement";
import { useCall } from "@/lib/useCall";
import { Problem, Title, Wait } from "./Frame";

export function Statements() {
  const [picked, setPicked] = useState(demo.statements[0].statement_id);
  const { status, data, error, run } = useCall<Reconciliation>();
  const load = useCallback(() => run((signal) => reconciliation(picked, signal)), [picked, run]);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <>
      <Title>Statement check</Title>
      <p className="soft" style={{ margin: ".35rem 0 1.25rem" }}>
        When money moves between two banks, both write it down. We compare our records with our partner
        bank&apos;s statement, to catch payments that are missing, doubled or wrong.
      </p>
      <div className="chips" role="group" aria-label="Customer">
        {demo.statements.map((s) => (
          <button
            key={s.statement_id}
            type="button"
            className="btn"
            aria-pressed={s.statement_id === picked}
            onClick={() => setPicked(s.statement_id)}
          >
            {s.holder}
          </button>
        ))}
      </div>
      {status === "failed" ? (
        <Problem retry={() => void load()}>{error}</Problem>
      ) : data ? (
        <Sheet key={picked} data={data} />
      ) : (
        <Wait rows={4} />
      )}
    </>
  );
}

// One column per payment: ours above, theirs below. Pairs that agree close up, in date order.
function Zip({ results }: { results: ReconResult[] }) {
  return (
    <div className="zip" aria-hidden="true">
      <span className="soft small">Our records</span>
      <div>
        {results.map((r, i) => {
          const kind = r.status === "matched" ? "good" : r.status === "in_transit" ? "moving" : "bad";
          return (
            <span key={i} className={kind} style={{ "--at": `${Math.round((i / results.length) * 1400)}ms` } as React.CSSProperties}>
              <i className={r.ledger_amount === null ? "none" : ""} />
              <i className={r.bank_amount === null ? "none" : ""} />
            </span>
          );
        })}
      </div>
      <span className="soft small">Their statement</span>
    </div>
  );
}

function Side({ title, amount, date, currency, none }: { title: string; amount: number | null; date: string | null; currency: string; none: string }) {
  return (
    <div className={`side-of ${amount === null ? "none" : ""}`}>
      <span className="soft small">{title}</span>
      {amount === null ? (
        <span>{none}</span>
      ) : (
        <>
          <strong>{money(amount, currency)}</strong>
          {date && <span className="soft small">{day(date)}</span>}
        </>
      )}
    </div>
  );
}

function Pair({ r, currency }: { r: ReconResult; currency: string }) {
  return (
    <li className="pair">
      <div className="row-head">
        <span>
          <strong>{party(r)}</strong>
          {method(r) && <span className="soft small"> {method(r)}</span>}
        </span>
        <span className={`tag ${["date_shifted", "duplicated"].includes(r.status) ? "warn" : "bad"}`}>{PROBLEMS[r.status]}</span>
      </div>
      <div className="sides">
        <Side
          title="Our records"
          amount={r.ledger_amount}
          date={r.ledger_day}
          currency={currency}
          none={r.status === "duplicated" ? "Recorded once" : "Nothing"}
        />
        <Side title="Their statement" amount={r.bank_amount} date={r.posted_on} currency={currency} none="Nothing" />
      </div>
      <p className="soft">{advice(r, currency)}</p>
    </li>
  );
}

function Sheet({ data }: { data: Reconciliation }) {
  const when = (r: ReconResult) => (r.posted_on ?? r.ledger_day)!;
  const results = [...data.results].sort((a, b) => when(a).localeCompare(when(b)));
  const wrong = results.filter((r) => !FINE.includes(r.status));
  const good = results.filter((r) => r.status === "matched");
  const moving = data.counts.in_transit ?? 0;
  return (
    <>
      <section className="panel" style={{ marginBottom: "1.25rem" }}>
        <p>
          <strong>
            {good.length} of {results.length} payments match
          </strong>{" "}
          from {day(data.period_from)} to {day(data.period_to)}, 2022.
          {moving > 0 && ` ${moving} ${moving > 1 ? "are" : "is"} still on the way, which is normal.`}
          {wrong.length > 0 ? ` ${wrong.length} need${wrong.length > 1 ? "" : "s"} a look.` : " Nothing needs a look."}
        </p>
        <Zip results={results} />
      </section>
      <ul className="pairs">
        {wrong.map((r, i) => (
          <Pair key={i} r={r} currency={data.currency} />
        ))}
      </ul>
      <details className="panel">
        <summary>Show the {good.length} that match</summary>
        <table className="table stack">
          <thead>
            <tr>
              <th>Date</th>
              <th>Payment</th>
              <th className="num">Our records</th>
              <th className="num">Their statement</th>
            </tr>
          </thead>
          <tbody>
            {good.map((r, i) => (
              <tr key={i}>
                <td data-l="Date">{day(when(r))}</td>
                <td data-l="Payment">{party(r)}</td>
                <td data-l="Our records" className="num">
                  {money(r.ledger_amount!, data.currency)}
                </td>
                <td data-l="Their statement" className="num">
                  {money(r.bank_amount!, data.currency)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </>
  );
}
