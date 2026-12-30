"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import demo from "@/data/demo.json";
import type { Customer } from "@/lib/api";
import { useBank } from "@/lib/bank";
import { initials } from "@/lib/format";
import { resolve } from "@/lib/starter";
import { tones } from "@/lib/tone";
import { Icon, type IconName, Mark } from "./Art";
import { SignOut } from "./Passage";

export const toneOf = (customers: Customer[], id: number) =>
  tones(customers.map((c) => c.name))[customers.findIndex((c) => c.id === id)];

// The digits come with the real account, a moment after a new bank first shows.
export const ending = (lastFour: string) => `ending ${lastFour || "····"}`;
export const Ending = ({ of }: { of: string }) => <>{ending(of).replace("e", "E")}</>;

export const Brand = () => (
  <Link className="brand" href="/">
    <Mark />
    Ledgerline
  </Link>
);

export const Avatar = ({ name, color = "pale" }: { name: string; color?: string }) => (
  <span className={`av ${color}`} aria-hidden="true">
    {initials(name)}
  </span>
);

export const Foot = () => (
  <footer className="foot">
    <span>Demo bank, no real money.</span>
    <Link href="/about/">About this project</Link>
  </footer>
);

// Moves focus to the new page's heading, so a screen reader says where you are.
export function Title({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus({ preventScroll: true }), []);
  return (
    <h1 ref={ref} tabIndex={-1}>
      {children}
    </h1>
  );
}

export function Wait({ rows = 3, children }: { rows?: number; children?: string }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setSlow(true), 5000);
    return () => clearTimeout(t);
  }, []);
  return (
    <div role="status">
      <p className={children || slow ? "soft" : "sr"} style={{ marginBottom: ".75rem" }}>
        {children ?? "Loading."}
        {slow && " The bank was asleep and is waking up. This can take about a minute."}
      </p>
      <div className="wait" aria-hidden="true">
        {Array.from({ length: rows }, (_, i) => (
          <span key={i} />
        ))}
      </div>
    </div>
  );
}

// Shown only if a change is taking long, which means the API was asleep.
export function Slow({ children }: { children: string }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setSlow(true), 2500);
    return () => clearTimeout(t);
  }, []);
  return (
    <p className="soft" role="status" style={{ marginTop: ".75rem" }}>
      {slow && children}
    </p>
  );
}

export function Problem({ children, retry }: { children: React.ReactNode; retry?: () => void }) {
  return (
    <div className="note" role="alert">
      <span>{children}</span>
      {retry && (
        <button type="button" className="btn" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function PlainFrame({ back, children }: { back: string; children: React.ReactNode }) {
  return (
    <>
      <header className="bar">
        <div>
          <Brand />
          <div className="me">
            <Link href="/">{back}</Link>
          </div>
        </div>
      </header>
      <main id="main" className="page">
        {children}
      </main>
      <Foot />
    </>
  );
}

export function CustomerFrame({
  tab,
  find,
  children,
}: {
  tab: "home" | "send";
  find: (customers: Customer[], real: (id: number) => number) => Customer | undefined;
  children: (customer: Customer, real: (id: number) => number) => React.ReactNode;
}) {
  const { status, bank, error, refresh } = useBank();
  const real = (id: number) => (bank ? resolve(bank, id) : id);
  const customer = bank ? find(bank.customers, real) : undefined;
  const tabs: [string, IconName, string, string][] = customer
    ? [
        ["home", "home", "Accounts", `/accounts/?customer=${customer.id}`],
        ["send", "send", "Send money", `/send/?customer=${customer.id}`],
      ]
    : [];
  return (
    <div className="cust">
      <header className="bar">
        <div>
          <Brand />
          <nav className="tabs" aria-label="Main">
            {tabs.map(([id, icon, name, href]) => (
              <Link key={id} href={href} aria-current={tab === id ? "page" : undefined}>
                <Icon name={icon} />
                {name}
              </Link>
            ))}
          </nav>
          <div className="me">
            {customer && (
              <>
                <span className="name">{customer.name}</span>
                <Avatar name={customer.name} color={toneOf(bank!.customers, customer.id)} />
              </>
            )}
            <SignOut from=".bar" />
          </div>
        </div>
      </header>
      <main id="main" className="page">
        {customer ? (
          children(customer, real)
        ) : status === "loading" ? (
          <Wait />
        ) : status === "failed" ? (
          <Problem retry={() => void refresh()}>{error}</Problem>
        ) : (
          <>
            <h1>This customer isn&apos;t on this device</h1>
            <p style={{ margin: ".5rem 0 1.25rem" }}>
              They may have been removed, or the link came from another browser.
            </p>
            <Link className="btn main" href="/">
              Go to sign in
            </Link>
          </>
        )}
      </main>
      <Foot />
    </div>
  );
}

const STAFF: [string, IconName, string][] = [
  ["/staff/", "flag", "To review"],
  ["/staff/statements/", "check", "Statements"],
  ["/staff/assistant/", "chat", "Assistant"],
];

export function StaffFrame({ children }: { children: React.ReactNode }) {
  const path = usePathname().replace(/\/?$/, "/").replace("/staff/case/", "/staff/");
  const { bank } = useBank();
  const left =
    demo.cases.filter((c) => (bank?.decisions[c.account_id] ?? "new") === "new").length +
    (bank?.holds.filter((h) => h.status === "held").length ?? 0);
  return (
    <div className="staff">
      <div className="side">
        <Brand />
        <nav aria-label="Staff">
          {STAFF.map(([href, icon, name]) => (
            <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>
              <Icon name={icon} />
              {name}
              {href === "/staff/" && left > 0 && <span className="count">{left}</span>}
            </Link>
          ))}
        </nav>
        <div className="me">
          <Avatar name="June Park" color="" />
          <span className="name">June Park</span>
          <SignOut from=".side" className="link" />
        </div>
      </div>
      <div>
        <main id="main" className="page">
          {children}
        </main>
        <Foot />
      </div>
    </div>
  );
}
