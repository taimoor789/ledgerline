"use client";

import { useState } from "react";

import { type Hold, review } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { relativeDay, usd } from "@/lib/format";
import { Avatar, Problem, Slow } from "./Frame";

const STATUS = { held: "On hold", approved: "Approved", blocked: "Blocked" } as const;
const TAG = { held: "warn", approved: "good", blocked: "bad" } as const;
const DECIDED_SHOWN = 3;

// Large payments made on the customer side wait here.
export function Holds() {
  const { bank } = useBank();
  // Ones decided during this visit stay where they were, so you see where the money went.
  const [here, setHere] = useState<number[]>([]);
  if (!bank) return null;
  const waiting = bank.holds.filter((h) => h.status === "held" || here.includes(h.id)).sort((a, b) => b.id - a.id);
  const decided = bank.holds.filter((h) => !waiting.includes(h)).slice(0, DECIDED_SHOWN);
  return (
    <section style={{ marginTop: "1.25rem" }}>
      <h2>Payments on hold</h2>
      <p className="soft" style={{ margin: ".25rem 0 1rem" }}>
        Payments of {usd(bank.hold_from)} or more wait here until you approve or block them.
      </p>
      {waiting.length === 0 && (
        <p className="panel soft">
          Nothing is waiting. To see one, sign in as Maya and send Tomás {usd(bank.hold_from)} or more.
        </p>
      )}
      <ul className="pairs">
        {waiting.map((h) => (
          <Card key={h.id} hold={h} onDecide={() => setHere((all) => [...all, h.id])} />
        ))}
      </ul>
      {decided.length > 0 && (
        <ul className="rank panel">
          {decided.map((h) => (
            <li key={h.id}>
              <span>
                {h.from_name} to {h.to_name}, {usd(h.amount)}
              </span>
              <span className={`tag ${TAG[h.status]}`}>{STATUS[h.status]}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Card({ hold, onDecide }: { hold: Hold; onDecide: () => void }) {
  const { open, update } = useBank();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const decide = async (decision: "approve" | "block") => {
    setBusy(true);
    setProblem(null);
    try {
      const { token } = await open();
      const next = await review(token, hold.id, decision);
      onDecide();
      update(token, next);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
    setBusy(false);
  };
  return (
    <li className="pair">
      <div className="row-head">
        <strong>
          {hold.from_name} to {hold.to_name}
        </strong>
        <span className={`tag ${TAG[hold.status]}`}>{STATUS[hold.status]}</span>
      </div>
      <div className={`travel live ${hold.status}`} aria-hidden="true">
        <Avatar name={hold.from_name} />
        <span className="path">
          <span className="coin">{usd(hold.amount)}</span>
        </span>
        <Avatar name={hold.to_name} />
      </div>
      <dl className="facts">
        <dt>Amount</dt>
        <dd>{usd(hold.amount)}</dd>
        <dt>Sent</dt>
        <dd>{relativeDay(hold.created_at)}</dd>
        {hold.note && (
          <>
            <dt>Note</dt>
            <dd>{hold.note}</dd>
          </>
        )}
        <dt>Largest payment before</dt>
        <dd>{hold.largest_before ? usd(hold.largest_before) : "None"}</dd>
        <dt>Paid {hold.to_name} before</dt>
        <dd>{hold.paid_before ? `${hold.paid_before} time${hold.paid_before > 1 ? "s" : ""}` : "Never"}</dd>
      </dl>
      <div aria-live="polite" style={{ marginTop: "1rem" }}>
        {hold.status === "held" ? (
          <div className="actions">
            <button type="button" className="btn main" disabled={busy} onClick={() => void decide("approve")}>
              Approve
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => void decide("block")}>
              Block
            </button>
          </div>
        ) : (
          <p>
            {hold.status === "approved"
              ? `The money is now in ${hold.to_name}'s account.`
              : `The money is back in ${hold.from_name}'s account.`}
          </p>
        )}
      </div>
      {busy && <Slow>The bank is waking up. This saves as soon as it&apos;s ready.</Slow>}
      {problem && <Problem>{problem}</Problem>}
    </li>
  );
}
