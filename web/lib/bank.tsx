"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, type Bank, openBank, readBank, wake } from "./api";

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
  // loading: not known yet. none: this browser has no bank, so one opens on the first action.
  status: "loading" | "none" | "ready" | "failed";
  bank: Bank | null;
  token: string | null;
  error: string | null;
  open: () => Promise<Session>;
  refresh: () => Promise<Bank | null>;
  update: (bank: Bank) => void;
  startOver: () => void;
};

const Context = createContext<Value | null>(null);

export function BankProvider({ children }: { children: React.ReactNode }) {
  // Undefined while the page is still static HTML.
  const token = useSyncExternalStore(subscribe, read, () => undefined);
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<{ token: string; message: string } | null>(null);
  const opening = useRef<Promise<Session> | null>(null);

  useEffect(wake, []);

  const load = useCallback(
    (from: string): Promise<Bank | null> =>
      readBank(from).then(
        (bank) => {
          setSession({ token: from, bank });
          setError(null);
          return bank;
        },
        (e) => {
          if (e instanceof ApiError && e.code === "unknown_visitor") write(null);
          else setError({ token: from, message: e instanceof Error ? e.message : String(e) });
          return null;
        },
      ),
    [],
  );

  const current = token && session?.token === token ? session : null;
  const missing = Boolean(token) && !current;
  useEffect(() => {
    if (token && missing) void load(token);
  }, [token, missing, load]);

  const open = useCallback(async () => {
    if (current) return current;
    // Two quick clicks share one new bank.
    opening.current ??= (async () => {
      try {
        const { token: made, ...bank } = await openBank();
        const next = { token: made, bank };
        setSession(next);
        write(made);
        return next;
      } finally {
        opening.current = null;
      }
    })();
    return opening.current;
  }, [current]);

  const value = useMemo<Value>(() => {
    const failed = !current && error !== null && error.token === token;
    return {
      status: token === undefined ? "loading" : !token ? "none" : current ? "ready" : failed ? "failed" : "loading",
      bank: current?.bank ?? null,
      token: token ?? null,
      error: failed ? error.message : null,
      open,
      refresh: () => (token ? load(token) : Promise.resolve(null)),
      update: (bank) => token && setSession({ token, bank }),
      startOver: () => write(null),
    };
  }, [token, current, error, open, load]);
  return <Context value={value}>{children}</Context>;
}

export function useBank(): Value {
  const value = useContext(Context);
  if (!value) throw new Error("BankProvider is missing");
  return value;
}
