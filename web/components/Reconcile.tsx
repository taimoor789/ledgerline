"use client";

import { useEffect, useState } from "react";

import demo from "@/data/demo.json";
import { type ReconResult, type Reconciliation, type Status, reconciliation } from "@/lib/api";
import { day, money } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Busy, Failed } from "./Status";

const NAMES: Record<Status, string> = {
  matched: "Matched",
  in_transit: "Not at the bank yet",
  missing: "Missing from the bank",
  duplicated: "Charged twice",
  amount_off: "Wrong amount",
  date_shifted: "Late",
  unknown_party: "Unknown party",
  unexplained: "Unexplained",
};
const FINE: Status[] = ["matched", "in_transit"];

function detail(r: ReconResult, currency: string): string {
  if (r.status === "duplicated") return `Same as line ${r.duplicate_of_line}`;
  if (r.status === "amount_off" && r.difference !== null)
    return `Bank shows ${money(Math.abs(r.difference), currency)} ${r.difference > 0 ? "more" : "less"}`;
  if (r.status === "date_shifted") return `${r.days_late} days after the ledger`;
  return "";
}

export function Reconcile() {
  const [picked, setPicked] = useState(demo.statements[0].statement_id);
  const { status, data, error, run } = useCall<Reconciliation>();
  useEffect(() => {
    run((signal) => reconciliation(picked, signal));
  }, [picked, run]);
  const planted = demo.statements.find((s) => s.statement_id === picked)?.planted_errors;
  return (
    <>
      <ul className="choices" aria-label="Statements">
        {demo.statements.map((s) => (
          <li key={s.statement_id}>
            <button
              type="button"
              aria-pressed={s.statement_id === picked}
              onClick={() => setPicked(s.statement_id)}
            >
              Statement {s.statement_id}
            </button>
          </li>
        ))}
      </ul>
      {(status === "busy" || status === "idle") && <Busy>Loading the statement.</Busy>}
      {status === "failed" && <Failed>{error}</Failed>}
      {status === "done" && data && <Sheet data={data} planted={planted} />}
    </>
  );
}

function Sheet({ data, planted }: { data: Reconciliation; planted?: number }) {
  const [all, setAll] = useState(false);
  const flagged = data.results.filter((r) => !FINE.includes(r.status));
  const shown = all ? data.results : flagged;
  return (
    <section className="sheet">
      <h2>
        {day(data.period_from)} to {day(data.period_to)}
      </h2>
      <p>
        {planted} errors were planted and {flagged.length} problems were flagged. The two can
        differ: some errors get missed, and some flags are false alarms.
      </p>
      <dl className="counts">
        {(Object.keys(NAMES) as Status[])
          .filter((s) => data.counts[s])
          .map((s) => (
            <div key={s}>
              <dt>{NAMES[s]}</dt>
              <dd className="mono">{data.counts[s]}</dd>
            </div>
          ))}
      </dl>
      <label className="check">
        <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
        Show matched payments too
      </label>
      <div className="scroll" tabIndex={0} role="region" aria-label="Statement lines">
        <table className="cards">
          <thead>
            <tr>
              <th className="num">Line</th>
              <th>Result</th>
              <th>Bank date</th>
              <th className="num">Bank amount</th>
              <th>Ledger date</th>
              <th className="num">Ledger amount</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i}>
                <td className="num" data-name="Line">{r.line_no}</td>
                <td data-name="Result" className={FINE.includes(r.status) ? "muted" : "bad"}>
                  {NAMES[r.status]}
                </td>
                <td data-name="Bank date">{r.posted_on && day(r.posted_on)}</td>
                <td className="num" data-name="Bank amount">
                  {r.bank_amount !== null && money(r.bank_amount, data.currency)}
                </td>
                <td data-name="Ledger date">{r.ledger_day && day(r.ledger_day)}</td>
                <td className="num" data-name="Ledger amount">
                  {r.ledger_amount !== null && money(r.ledger_amount, data.currency)}
                </td>
                <td data-name="Details">
                  <div>
                    {detail(r, data.currency)}
                    {r.description && <div className="muted small">{r.description}</div>}
                    {!r.description && `Ledger entry ${r.entry_id}`}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
