"use client";

import { useState } from "react";

import demo from "@/data/demo.json";
import { type Investigation, investigate } from "@/lib/api";
import { day, labels, money, nameAccounts } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Graph } from "./Graph";
import { Busy, Failed } from "./Status";

const short = (name: string) => name.split(":")[1] ?? name;

export function Investigate() {
  const [picked, setPicked] = useState<number | null>(null);
  const { status, data, error, run } = useCall<Investigation>();
  const example = demo.accounts.find((a) => a.account_id === picked);
  const go = (id: number) => {
    setPicked(id);
    run((signal) => investigate(id, demo.until, demo.days, signal));
  };
  return (
    <>
      <h2 id="pick">Pick an account</h2>
      <p className="muted">
        Some of these belong to laundering rings and some don&apos;t. You&apos;ll see which after
        each run.
      </p>
      <ul className="choices" aria-labelledby="pick">
        {demo.accounts.map((a) => (
          <li key={a.account_id}>
            <button
              type="button"
              className="mono"
              aria-pressed={a.account_id === picked}
              disabled={status === "busy"}
              onClick={() => go(a.account_id)}
            >
              {short(a.name)}
            </button>
          </li>
        ))}
      </ul>
      {status === "busy" && <Busy>Tracing payments and writing the report.</Busy>}
      {status === "failed" && <Failed>{error}</Failed>}
      {status === "done" && data && picked !== null && (
        <Report data={data} start={picked} labelled={example?.labelled} />
      )}
    </>
  );
}

function Verdict({ flagged, labelled }: { flagged: boolean; labelled?: string }) {
  const dirty = labelled === "laundering";
  return (
    <>
      <p className="answer">{flagged ? "Flagged for review" : "Not flagged"}</p>
      {labelled && (
        <p>
          The dataset labels this account as {dirty ? "part of a laundering ring" : "innocent"}, so
          the rules were{" "}
          <strong className={flagged === dirty ? "good" : "bad"}>
            {flagged === dirty ? "right" : "wrong"}
          </strong>{" "}
          here.
        </p>
      )}
    </>
  );
}

function Report({
  data,
  start,
  labelled,
}: {
  data: Investigation;
  start: number;
  labelled?: string;
}) {
  const names = labels(data.graph.nodes);
  const name = (id: number) => names.get(id) ?? String(id);
  const { edges } = data.graph;
  return (
    <div aria-live="polite">
      <section className="sheet">
        <Verdict flagged={data.suspicious} labelled={labelled} />
        {data.report ? (
          <>
            <p>{nameAccounts(data.report.summary, names)}</p>
            <ul className="findings">
              {data.report.findings.map((f, i) => (
                <li key={i}>
                  {nameAccounts(f.text, names)} <span className="muted small">[{f.cites.join(", ")}]</span>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="warn">
            {data.error ?? "The report couldn't be written."} The flag and the ranking don&apos;t
            depend on it.
          </p>
        )}
        {data.unsupported_numbers.length > 0 && (
          <p className="warn">
            Check these numbers: they aren&apos;t in the records the report cites:{" "}
            {data.unsupported_numbers.join(", ")}
          </p>
        )}
      </section>
      <div className="split">
        <section className="sheet">
          <h2>How the money moved</h2>
          {edges.length ? (
            <Graph start={start} edges={edges} ranking={data.ranking} name={name} />
          ) : (
            <p>No payments in this period.</p>
          )}
        </section>
        <section className="sheet">
          <h2>Most connected accounts</h2>
          <p className="muted small">Some are linked only by dealing with the same accounts.</p>
          <ol className="ranked">
            {data.ranking.map((id, i) => (
              <li key={id}>
                <span className="n">{i + 1}</span>
                <span className="mono">{name(id)}</span>
              </li>
            ))}
          </ol>
        </section>
      </div>
      {edges.length > 0 && (
        <details className="sheet">
          <summary>All {edges.length} payments in the picture</summary>
          <div className="scroll" tabIndex={0} role="region" aria-label="Payments">
            <table>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>From</th>
                  <th>To</th>
                  <th className="num">Amount</th>
                  <th>Type</th>
                </tr>
              </thead>
              <tbody>
                {edges.map((e) => (
                  <tr key={`${e.entry_id}:${e.from_account_id}:${e.to_account_id}`}>
                    <td>{day(e.occurred_at)}</td>
                    <td className="mono">{name(e.from_account_id)}</td>
                    <td className="mono">{name(e.to_account_id)}</td>
                    <td className="num">{money(e.sent_minor, e.sent_currency)}</td>
                    <td>{e.payment_format}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </div>
  );
}
