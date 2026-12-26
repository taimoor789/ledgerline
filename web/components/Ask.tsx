"use client";

import { useState } from "react";

import { type Answer, ask } from "@/lib/api";
import { cell } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Busy, Failed } from "./Status";

const EXAMPLES = [
  "Which 3 currencies had the most payments?",
  "Which bank sent the most payments on 5 September 2022?",
  "What was the largest US dollar payment made by cheque?",
  "What is the home address of the owner of account 800240B70?",
];

export function Ask() {
  const [question, setQuestion] = useState("");
  const { status, data, error, run } = useCall<Answer>();
  const go = (q: string) => {
    setQuestion(q);
    run((signal) => ask(q, signal));
  };
  return (
    <>
      <form
        className="line"
        onSubmit={(e) => {
          e.preventDefault();
          if (question.trim()) go(question.trim());
        }}
      >
        <label className="grow">
          Your question
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            maxLength={500}
            required
            autoComplete="off"
          />
        </label>
        <button className="main" disabled={status === "busy"}>
          Ask
        </button>
      </form>
      <ul className="choices" aria-label="Example questions">
        {EXAMPLES.map((q) => (
          <li key={q}>
            <button type="button" disabled={status === "busy"} onClick={() => go(q)}>
              {q}
            </button>
          </li>
        ))}
      </ul>
      {status === "busy" && <Busy>Writing and running the query.</Busy>}
      {status === "failed" && <Failed>{error}</Failed>}
      {status === "done" && data && <Result data={data} />}
    </>
  );
}

function Result({ data }: { data: Answer }) {
  if (data.outcome === "refused")
    return (
      <section className="sheet" aria-live="polite">
        <h2>The ledger can&apos;t answer that</h2>
        <p>{data.answer}</p>
      </section>
    );
  if (data.outcome === "failed")
    return <Failed>No working query for that question. Try wording it differently.</Failed>;
  return (
    <section className="sheet" aria-live="polite">
      {data.answer && <p className="answer">{data.answer}</p>}
      {data.error && <p className="warn">{data.error} The rows below are still correct.</p>}
      {data.rows.length === 0 ? (
        <p>No rows matched.</p>
      ) : (
        <div className="scroll" tabIndex={0} role="region" aria-label="Query result">
          <table>
            <thead>
              <tr>
                {data.columns.map((c, i) => (
                  <th key={i} className={typeof data.rows[0][i] === "number" ? "num" : undefined}>
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r, i) => (
                <tr key={i}>
                  {r.map((v, j) => (
                    <td key={j} className={typeof v === "number" ? "num" : undefined}>
                      {cell(v)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small">
        {data.truncated ? `Showing the first ${data.row_count} rows. ` : ""}
        {data.columns.some((c) => c.includes("minor")) &&
          "Columns ending in “minor” count the currency's smallest unit, such as cents."}
      </p>
      <details open>
        <summary>The query it ran</summary>
        <pre>{data.sql}</pre>
      </details>
    </section>
  );
}
