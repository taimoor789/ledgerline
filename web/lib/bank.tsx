"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, type Bank, openBank, readBank, wake } from "./api";
import { keepBank, lastBank } from "./saved";
import { STARTER } from "./starter";

// This browser's practice bank. The token is the only way back in, so it stays in localStorage.
const KEY = "ledgerline-visitor";
const listeners = new Set<() => void>();
let fallback: string | null = null; // for browsers that block storage

function read(): string | null {
  try {
    return localStorage.getItem(KEY) ?? fallback;
  } catch {
    return fallback;
  }
}

function write(token: string | null) {
  fallback = token;
  try {
    if (token) localStorage.setItem(KEY, token);
    else localStorage.removeItem(KEY);
  } catch {
    // Kept in memory instead, until the page closes.
  }
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    removeEventListener("storage", listener);
  };
}

type Session = { token: string; bank: Bank };
type Value = {
  status: "loading" | "ready" | "failed";
  bank: Bank | null;
  token: string | null; // null: nothing opened yet, so `bank` is the starter
  untouched: boolean; // still exactly the starter's customers and payments
  error: string | null;
  open: () => Promise<Session>;
  refresh: () => Promise<Bank | null>;
  update: (token: string, bank: Bank) => void;
  startOver: () => void;
};

const Context = createContext<Value | null>(null);

export function BankProvider({ children }: { children: React.ReactNode }) {
  // Undefined while the page is still static HTML.
  const token = useSyncExternalStore(subscribe, read, () => undefined);
  const [session, setSession] = useState<Session | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const [error, setError] = useState<{ token: string; message: string } | null>(null);
  const live = useRef<Session | null>(null);
  const opening = useRef<Promise<Session> | null>(null);

  useEffect(wake, []);

  const keep = useCallback((next: Session) => {
    live.current = next;
    setSession(next);
    setError(null);
    keepBank(next.token, next.bank);
  }, []);

  const load = useCallback(
    (from: string): Promise<Bank | null> =>
      readBank(from).then(
        (bank) => {
          if (read() === from) keep({ token: from, bank });
          return bank;
        },
        (e) => {
          if (e instanceof ApiError && e.code === "unknown_visitor") {
            if (read() === from) write(null);
          } else setError({ token: from, message: e instanceof Error ? e.message : String(e) });
          return null;
        },
      ),
    [keep],
  );

  const current = token && session?.token === token ? session : null;
  const missing = Boolean(token) && !current;
  useEffect(() => {
    if (token && missing) void load(token);
  }, [token, missing, load]);

  // Another tab may have moved money, so look again when this one comes back into view.
  useEffect(() => {
    const look = () => {
      const have = read();
      if (document.visibilityState === "visible" && have && live.current?.token === have) {
        setOpened(null);
        void load(have);
      }
    };
    document.addEventListener("visibilitychange", look);
    return () => document.removeEventListener("visibilitychange", look);
  }, [load]);

  // The visitor's real bank, opened now if they don't have one. Every change waits for this.
  const open = useCallback(async () => {
    const have = read();
    if (have && live.current?.token === have) return live.current;
    if (have) {
      const bank = await load(have);
      if (bank) return { token: have, bank };
      if (read()) throw new ApiError("offline", "Couldn't reach the bank. Check your connection and try again.");
    }
    // Two quick clicks share one new bank.
    opening.current ??= (async () => {
      try {
        const { token: made, ...bank } = await openBank();
        const next = { token: made, bank };
        keep(next);
        setOpened(made);
        write(made);
        return next;
      } finally {
        opening.current = null;
      }
    })();
    return opening.current;
  }, [load, keep]);

  const before = useMemo(() => (token ? lastBank(token) : null), [token]);
  const value = useMemo<Value>(() => {
    const bank = current?.bank ?? before ?? (token === null ? STARTER : null);
    const failed = !bank && error !== null && error.token === token;
    return {
      status: bank ? "ready" : failed ? "failed" : "loading",
      bank,
      token: token ?? null,
      untouched: token === null || (token !== undefined && token === opened),
      error: failed ? error.message : null,
      open,
      refresh: () => {
        const now = read();
        setOpened(null);
        return now ? load(now) : Promise.resolve(null);
      },
      update: (from, next) => keep({ token: from, bank: next }),
      startOver: () => write(null),
    };
  }, [token, current, before, opened, error, open, load, keep]);
  return <Context value={value}>{children}</Context>;
}

export function useBank(): Value {
  const value = useContext(Context);
  if (!value) throw new Error("BankProvider is missing");
  return value;
}
