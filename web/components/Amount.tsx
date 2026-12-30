"use client";

import { useEffect, useState } from "react";

import { usd } from "@/lib/format";

// What each balance last showed, so a change counts from there. Signing in starts from zero.
const shown = new Map<string, number>();
export const forgetAmounts = () => shown.clear();

const STEPS = 1000;

// The steps are whole cents, and the last one is always the exact amount.
function useCount(name: string, to: number, ms: number): number {
  const [now, setNow] = useState(() => shown.get(name) ?? 0);
  useEffect(() => {
    const from = shown.get(name) ?? 0;
    shown.set(name, to);
    const still = from === to || matchMedia("(prefers-reduced-motion: reduce)").matches;
    const began = performance.now();
    let frame = requestAnimationFrame(function tick(at) {
      const left = still ? 0 : Math.max(0, STEPS - Math.floor(((at - began) / ms) * STEPS));
      const eased = Math.floor((left * left * left) / (STEPS * STEPS)); // fast, then settling
      setNow(to - Math.trunc((to - from) / STEPS) * eased - Math.trunc((((to - from) % STEPS) * eased) / STEPS));
      if (left > 0) frame = requestAnimationFrame(tick);
    });
    return () => cancelAnimationFrame(frame);
  }, [name, to, ms]);
  return now;
}

export function Amount({ name, cents }: { name: string; cents: number }) {
  const now = useCount(name, cents, 900);
  return (
    <>
      <span aria-hidden="true">{usd(now)}</span>
      <span className="sr">{usd(cents)}</span>
    </>
  );
}
