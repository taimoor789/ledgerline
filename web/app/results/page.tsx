import type { Metadata } from "next";

import s from "@/data/scores.json";
import { group } from "@/lib/format";

export const metadata: Metadata = { title: "Results" };

type Bar = { name: string; value: number; ours?: boolean };

function Result({
  title,
  source,
  bars,
  max,
  unit = "",
  children,
}: {
  title: string;
  source: { commit: string; date: string };
  bars: Bar[];
  max: number;
  unit?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="result">
      <div>
        <h2>{title}</h2>
        {children}
        <p className="muted small">
          Measured {source.date} on commit{" "}
          <a className="mono" href={`https://github.com/taimoor789/ledgerline/commit/${source.commit}`}>
            {source.commit.slice(0, 7)}
          </a>
        </p>
      </div>
      <dl className="bars">
        {bars.map((b) => (
          <div key={b.name} className={b.ours ? "ours" : undefined}>
            <dt>{b.name}</dt>
            <dd className="mono">
              {group(String(b.value))}
              {unit}
            </dd>
            <dd className="bar" aria-hidden="true">
              <i style={{ width: `${(100 * b.value) / max}%` }} />
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

export default function Page() {
  const { questions: q, investigations: i, reconciliation: r, transfers: t, outbox: o, injection: j } = s;
  return (
    <>
      <h1>How well it works, measured</h1>
      <p className="lead">
        Every number comes from a saved test run, including the unflattering ones. Speeds were
        measured on a laptop.
      </p>
      <Result
        title="Questions answered correctly"
        source={s.sources.questions}
        max={100}
        unit="%"
        bars={[
          { name: "Answerable questions", value: Math.round((100 * q.right.correct) / q.right.total), ours: true },
          { name: "Unanswerable questions refused", value: Math.round((100 * q.refused.correct) / q.refused.total), ours: true },
        ]}
      >
        <p>
          {q.right.correct} of {q.right.total} answers matched a reference query, and{" "}
          {q.refused.correct} of {q.refused.total} trick questions were turned down. The questions
          were written by AI and haven&apos;t been reviewed by a person yet.
        </p>
      </Result>
      <Result
        title="Finding laundering partners"
        source={s.sources.investigations}
        max={i.best_possible}
        bars={[
          { name: "Fixed rules, used here", value: i.rules, ours: true },
          { name: "Closest accounts first", value: i.closest_first },
          { name: "AI model ranking them", value: i.llm },
        ]}
      >
        <p>
          Correct names among the top ten for {i.laundering_cases} laundering cases. The best
          possible is {i.best_possible}. The AI model lost to simple rules, so it only writes the
          report. One of its cases didn&apos;t finish.
        </p>
        <p>
          The rules flagged {i.flagged.laundering} of {i.laundering_cases} laundering accounts, but
          also {i.flagged.innocent} of {i.innocent_cases} innocent ones.
        </p>
      </Result>
      <Result
        title="Catching bank statement errors"
        source={s.sources.reconciliation}
        max={r.matcher.planted}
        bars={[
          { name: "Caught", value: r.matcher.caught_any_way, ours: true },
          { name: "Caught and named correctly", value: r.matcher.caught_and_named, ours: true },
          { name: "Named correctly by exact matching alone", value: r.exact_only.caught_and_named },
        ]}
      >
        <p>
          Out of {r.matcher.planted} errors planted in {group(String(r.lines))} statement lines,
          with {r.matcher.false_alarms} false alarms against {r.exact_only.false_alarms} for exact
          matching. The errors are invented, so a real bank could behave differently.
        </p>
      </Result>
      <Result
        title="Transfers per second on one busy account"
        source={s.sources.transfers}
        max={t.locking}
        bars={[
          { name: "Row locks, used here", value: t.locking, ours: true },
          { name: "Serializable transactions", value: t.serializable },
          { name: "Optimistic versions", value: t.optimistic },
        ]}
      >
        <p>64 clients at once, all paying into the same account. All three keep the books balanced.</p>
      </Result>
      <section className="result">
        <div>
          <h2>Tricking the AI model</h2>
          <p>
            {j.attacks} attempts hid instructions in payment notes, account names or questions.{" "}
            {j.changed_verdict === 0 ? "None" : j.changed_verdict} changed a verdict or a ranking.
            A strict automatic check marked {j.marked_by_check} reports, but each of those only
            quoted the trick and rejected it.
          </p>
        </div>
        <div>
          <h2>Events reach the report</h2>
          <p>
            95% of transfers were counted in the daily report within {o.lag_p95_ms} ms, at about{" "}
            {group(String(Math.round(o.transfers_per_s / 10) * 10))} transfers a second. Every one was counted exactly
            once.
          </p>
        </div>
      </section>
    </>
  );
}
