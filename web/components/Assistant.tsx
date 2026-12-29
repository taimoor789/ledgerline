"use client";

import { useState } from "react";

import demo from "@/data/demo.json";
import { type Answer, ask } from "@/lib/api";
import { table } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Problem, Title, Wait } from "./Frame";

const EXAMPLES = [
  `How many payments did ${demo.cases[3].holder} send, in each currency?`,
  "Which 3 currencies had the most payments?",
  "What was the largest US dollar payment made by cheque?",
  "Which account received the most payments?",
];

export function Assistant() {
  const [text, setText] = useState("");
  const [asked, setAsked] = useState("");
  const { status, data, error, run } = useCall<Answer>();
  const go = (question: string) => {
    setText(question);
    setAsked(question);
    void run((signal) => ask(question, signal));
  };
  return (
    <div style={{ maxWidth: "46rem" }}>
      <Title>Ask about business accounts and payments</Title>
      <p className="soft" style={{ margin: ".35rem 0 1.25rem" }}>
        Covers business accounts, their balances, and payments from 1 to 10 September 2022. Savings accounts and
        personal customers like Maya aren&apos;t included.
      </p>
      <form
        className="ask"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim()) go(text.trim());
        }}
      >
        <input
          type="text"
          aria-label="Your question"
          placeholder="Type a question"
          maxLength={500}
          autoComplete="off"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button className="btn main" disabled={status === "busy"}>
          Ask
        </button>
      </form>
      <div className="chips">
        {EXAMPLES.map((q) => (
          <button key={q} type="button" className="btn" disabled={status === "busy"} onClick={() => go(q)}>
            {q}
          </button>
        ))}
      </div>
      <div aria-live="polite">
        {status === "busy" && <Wait rows={1}>Looking that up.</Wait>}
        {status === "failed" && <Problem>{error}</Problem>}
        {status === "done" && data && (
          <section className="panel">
            <p className="said">{asked}</p>
            <Reply data={data} />
          </section>
        )}
      </div>
    </div>
  );
}

function Reply({ data }: { data: Answer }) {
  if (data.outcome === "failed") return <p>I couldn&apos;t find an answer. Try asking it another way.</p>;
  if (data.outcome === "refused") {
    return (
      <>
        <p className="answer">I don&apos;t have that information.</p>
        <p className="soft">
          I only know business accounts: their balances, and who they paid from 1 to 10 September 2022. I don&apos;t
          have savings accounts, personal customers or contact details, and I can&apos;t make changes.
        </p>
      </>
    );
  }
  const { heads, body } = table(data.columns, data.rows);
  // One value needs no table, unless the sentence around it is missing.
  const show = body.length > 1 || (!data.answer && body.length > 0);
  return (
    <>
      {data.answer && <p className="answer">{data.answer}</p>}
      {data.error && <p className="note mild">{data.error} The figures below are still correct.</p>}
      {!data.answer && body.length === 0 && <p>I couldn&apos;t find anything for that.</p>}
      {show && (
        <div className="scroll" tabIndex={0} role="region" aria-label="Figures">
          <table className="table">
            <thead>
              <tr>
                {heads.map((h, i) => (
                  <th key={i}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((r, i) => (
                <tr key={i}>
                  {r.map((v, j) => (
                    <td key={j}>{v}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data.truncated && <p className="soft small">Showing the first {data.row_count}.</p>}
    </>
  );
}
