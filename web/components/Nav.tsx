"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const PAGES = [
  ["/", "Ask"],
  ["/investigate/", "Investigate"],
  ["/reconcile/", "Reconcile"],
  ["/results/", "Results"],
];

export function Nav() {
  const here = usePathname().replace(/\/?$/, "/");
  return (
    <header className="top">
      <div className="wrap">
        <Link className="brand" href="/">
          Ledgerline
        </Link>
        <nav aria-label="Main">
          {PAGES.map(([href, name]) => (
            <Link key={href} href={href} aria-current={here === href ? "page" : undefined}>
              {name}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  );
}
