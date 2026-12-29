"use client";

import { useCallback, useEffect, useState } from "react";

import demo from "@/data/demo.json";
import { type Reconciliation, reconciliation } from "@/lib/api";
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
        Payments to and from other banks go through our partner bank. We compare its statement with our
        own records, to catch mistakes on either side.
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
        <Sheet data={data} />
      ) : (
        <Wait rows={4} />
      )}
    </>
  );
}

function Sheet({ data }: { data: Reconciliation }) {
  const wrong = data.results.filter((r) => !FINE.includes(r.status));
  const matched = data.counts.matched ?? 0;
  const moving = data.counts.in_transit ?? 0;
  return (
    <>
      <p style={{ marginBottom: "1rem" }}>
        <strong>
          {matched} of {data.results.length} payments match
        </strong>{" "}
        from {day(data.period_from)} to {day(data.period_to)}, 2022.
        {moving > 0 && ` ${moving} ${moving > 1 ? "are" : "is"} still on the way, which is normal.`}
        {wrong.length > 0 ? ` ${wrong.length} need${wrong.length > 1 ? "" : "s"} a look:` : " Nothing needs a look."}
      </p>
      {wrong.length > 0 && (
        <div className="panel flush">
          <table className="table stack">
            <thead>
              <tr>
                <th>Date</th>
                <th>Payment</th>
                <th className="num">Partner bank says</th>
                <th className="num">Our records say</th>
                <th>What to do</th>
              </tr>
            </thead>
            <tbody>
              {wrong.map((r, i) => (
                <tr key={i}>
                  <td data-l="Date">{day((r.posted_on ?? r.ledger_day)!)}</td>
                  <td data-l="Payment">
                    <span>
                      {party(r)}
                      {method(r) && (
                        <>
                          <br />
                          <span className="soft small">{method(r)}</span>
                        </>
                      )}
                    </span>
                  </td>
                  <td data-l="Partner bank" className="num">
                    {r.bank_amount === null ? "Nothing" : money(r.bank_amount, data.currency)}
                  </td>
                  <td data-l="Our records" className="num">
                    {r.status === "duplicated" ? "Listed once" : r.ledger_amount === null ? "Nothing" : money(r.ledger_amount, data.currency)}
                  </td>
                  <td data-l="What to do">
                    <span>
                      <span className={`tag ${["date_shifted", "duplicated"].includes(r.status) ? "warn" : "bad"}`}>
                        {PROBLEMS[r.status]}
                      </span>
                      <br />
                      <span className="soft small">{advice(r, data.currency)}</span>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
