"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import demo from "@/data/demo.json";
import { decide, type Decision, type Investigation, investigate } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { type Case, pattern, reason, TAGS, VERDICTS } from "@/lib/cases";
import { labels, nameAccounts } from "@/lib/format";
import { useCall } from "@/lib/useCall";
import { Icon } from "./Art";
import { Problem, Slow, Title, Wait } from "./Frame";
import { MoneyMap } from "./MoneyMap";

export function CaseView() {
  const id = Number(useSearchParams().get("account"));
  const found = demo.cases.find((c) => c.account_id === id);
  return (
    <>
      <Link className="back" href="/staff/">
        <Icon name="next" />
        Accounts to review
      </Link>
      {found ? <View key={id} found={found} /> : <h1>There&apos;s no case for this account</h1>}
    </>
  );
}

function View({ found }: { found: Case }) {
  const { bank } = useBank();
  const { status, data, error, run } = useCall<Investigation>();
  const load = useCallback(
    () => run((signal) => investigate(found.account_id, demo.until, demo.days, signal)),
    [run, found.account_id],
  );
  useEffect(() => {
    void load();
  }, [load]);
  const decision = bank?.decisions[found.account_id] ?? "new";
  const names = data && labels(data.graph.nodes, data.holders);
  const name = (id: number) => names?.get(id) ?? `Account ${id}`;
  return (
    <>
      <div className="head" style={{ marginBottom: ".75rem" }}>
        <Title>{found.holder}</Title>
        <span className={`tag ${TAGS[decision]}`}>{VERDICTS[decision]}</span>
      </div>
      <p className="why">
        {reason(found)}. {pattern(found)}
      </p>
      <section className="panel">
        <h2>Where the money went</h2>
        {status === "failed" ? (
          <Problem retry={() => void load()}>{error}</Problem>
        ) : data ? (
          <MoneyMap start={found.account_id} edges={data.graph.edges} ranking={data.ranking} name={name} />
        ) : (
          <Wait rows={4}>Following the payments and writing the report.</Wait>
        )}
      </section>
      <div className="cols" style={{ marginTop: "1.25rem", gap: "1.25rem" }}>
        <section className="panel report">
          <h2>Report</h2>
          {data && names ? <Report data={data} names={names} /> : status !== "failed" && <Wait rows={3} />}
        </section>
        <div>
          {data && data.ranking.length > 0 && (
            <section className="panel">
              <h2>Most connected</h2>
              <ol className="rank">
                {data.ranking.slice(0, 5).map((id) => (
                  <li key={id}>{name(id)}</li>
                ))}
              </ol>
            </section>
          )}
          <Decide account={found.account_id} decision={decision} />
        </div>
      </div>
    </>
  );
}

function Report({ data, names }: { data: Investigation; names: Map<number, string> }) {
  if (!data.report)
    return (
      <p>
        {data.error?.includes("usage")
          ? data.error
          : "The report couldn't be written this time."}{" "}
        The map and the flag don&apos;t depend on it.
      </p>
    );
  return (
    <>
      <p>{nameAccounts(data.report.summary, names)}</p>
      {data.unsupported_numbers.length > 0 && (
        <p className="note mild">
          Double-check these figures before relying on them: {data.unsupported_numbers.join(", ")}
        </p>
      )}
      <details>
        <summary>More detail</summary>
        <ul className="points">
          {data.report.findings.map((f, i) => (
            <li key={i}>{nameAccounts(f.text, names)}</li>
          ))}
        </ul>
      </details>
    </>
  );
}

function Decide({ account, decision }: { account: number; decision: Decision }) {
  const { open, update } = useBank();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const choose = async (choice: Decision) => {
    setBusy(true);
    setProblem(null);
    try {
      const { token } = await open();
      update(token, await decide(token, account, choice));
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
    setBusy(false);
  };
  return (
    <section className="panel">
      <h2>Your decision</h2>
      <p className="soft small" style={{ marginBottom: ".9rem" }}>
        Escalate if you can&apos;t explain the payments. A senior investigator would then decide whether to report it to
        the authorities.
      </p>
      <div aria-live="polite">
        {decision === "new" ? (
          <div className="actions">
            <button type="button" className="btn main" disabled={busy} onClick={() => void choose("escalated")}>
              Escalate
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => void choose("fine")}>
              Looks fine
            </button>
          </div>
        ) : (
          <>
            <p>Marked as “{VERDICTS[decision]}”.</p>
            <button type="button" className="link" disabled={busy} onClick={() => void choose("new")}>
              Reopen case
            </button>
          </>
        )}
      </div>
      {busy && <Slow>The bank is waking up. This saves as soon as it&apos;s ready.</Slow>}
      {problem && <Problem>{problem}</Problem>}
    </section>
  );
}
