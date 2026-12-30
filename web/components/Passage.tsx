"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

import { forgetAmounts } from "./Amount";
import { Engraving } from "./Art";

// Signing in or out: the engraved panel you're looking at covers the screen, then settles into a
// panel of the next page. `from` and `to` are selectors for those two.
type Trip = { href: string; from: string; to: string; color: string; words?: string };
const Context = createContext<(trip: Trip) => void>(() => {});
export const usePassage = () => useContext(Context);

const EASE = "cubic-bezier(.7,0,.2,1)";
const FULL = "inset(0px 0px 0px 0px round 0px)";

function shape(el: Element): string {
  const r = el.getBoundingClientRect();
  const sides = [r.top, innerWidth - r.right, innerHeight - r.bottom, r.left];
  return `inset(${sides.map((s) => `${Math.max(0, s)}px`).join(" ")} round ${getComputedStyle(el).borderRadius})`;
}

const pause = (ms: number) => new Promise((done) => setTimeout(done, ms));

async function appear(selector: string): Promise<Element | null> {
  for (let i = 0; i < 100; i++) {
    const found = document.querySelector(selector);
    if (found) return found;
    await pause(20);
  }
  return null;
}

export function PassageProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [trip, setTrip] = useState<Trip | null>(null);
  const cover = useRef<HTMLDivElement>(null);
  const go = useCallback(
    (next: Trip) => {
      forgetAmounts();
      if (matchMedia("(prefers-reduced-motion: reduce)").matches) router.push(next.href);
      else setTrip(next);
    },
    [router],
  );
  useEffect(() => {
    const el = cover.current;
    if (!trip || !el) return;
    let live = true;
    const move = (frames: Keyframe[], duration: number) =>
      el.animate(frames, { duration, easing: EASE, fill: "forwards" }).finished;
    void (async () => {
      const start = document.querySelector(trip.from);
      await move([{ clipPath: start ? shape(start) : FULL }, { clipPath: FULL }], 420);
      if (!live) return;
      router.push(trip.href);
      const [end] = await Promise.all([appear(trip.to), pause(trip.words ? 260 : 60)]);
      if (!live) return;
      el.classList.add("leaving");
      if (end) await move([{ clipPath: FULL }, { clipPath: shape(end) }], 520);
      await move([{ opacity: 1 }, { opacity: 0 }], 160);
      if (live) setTrip(null);
    })();
    return () => {
      live = false;
    };
  }, [trip, router]);
  return (
    <Context value={go}>
      {children}
      {trip && (
        <div ref={cover} className={`passage ${trip.color}`} aria-hidden="true">
          <Engraving seed="ledgerline-door" lines={44} strength={0.34} />
          {trip.words && <p>{trip.words}</p>}
        </div>
      )}
    </Context>
  );
}

// A link that signs out. Opening it in a new tab still works.
export function SignOut({ from, className }: { from: string; className?: string }) {
  const go = usePassage();
  return (
    <Link
      className={className}
      href="/"
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        go({ href: "/", from, to: ".door .art", color: "" });
      }}
    >
      Sign out
    </Link>
  );
}
