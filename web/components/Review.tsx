"use client";

import Link from "next/link";

import demo from "@/data/demo.json";
import { useBank } from "@/lib/bank";
import { reason, TAGS, VERDICTS } from "@/lib/cases";
import { money } from "@/lib/format";
import { Title } from "./Frame";
import { Holds } from "./Holds";

export function Review() {
  const { bank } = useBank();
  return (
    <>
      <Title>To review</Title>
      <Holds />
      <div className="head" style={{ margin: "2.25rem 0 1rem" }}>
        <div>
          <h2>Money laundering alerts</h2>
          <p className="soft">
            Our software flagged these business customers for how they moved money in September 2022. It&apos;s
            often wrong, so a person reviews every alert.
          </p>
        </div>
      </div>
      <div className="panel flush">
        <table className="table stack">
          <thead>
            <tr>
              <th>Account holder</th>
              <th>Why it was flagged</th>
              <th className="num">Money in</th>
              <th className="num">Money out</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {demo.cases.map((c) => {
              const decision = bank?.decisions[c.account_id] ?? "new";
              return (
                <tr key={c.account_id}>
                  <td data-l="Holder">
                    <Link href={`/staff/case/?account=${c.account_id}`}>{c.holder}</Link>
                  </td>
                  <td data-l="Why">{reason(c)}</td>
                  <td data-l="Money in" className="num">
                    {money(c.received, c.currency)}
                  </td>
                  <td data-l="Money out" className="num">
                    {money(c.sent, c.currency)}
                  </td>
                  <td data-l="Status">
                    <span className={`tag ${TAGS[decision]}`}>{VERDICTS[decision]}</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
