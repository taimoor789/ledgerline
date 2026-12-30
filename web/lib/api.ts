import questions from "@/data/questions.json";

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Account = {
  id: number;
  kind: "checking" | "savings";
  label: string;
  last_four: string;
  balance: number;
};
export type CustomerKind = "personal" | "business";
export type Customer = { id: number; name: string; kind: CustomerKind; accounts: Account[] };
export type Payee = { id: number; name: string; last_four: string };
export type Decision = "new" | "escalated" | "fine";
export type Hold = {
  id: number;
  from_name: string;
  to_name: string;
  amount: number;
  note: string | null;
  status: "held" | "approved" | "blocked";
  largest_before: number;
  paid_before: number;
  created_at: string;
};
export type Bank = {
  customers: Customer[];
  payees: Payee[];
  decisions: Record<string, Decision>;
  max_customers: number;
  hold_from: number;
  holds: Hold[];
};
export type Payment = {
  id: number;
  entry_id: number;
  account_id: number;
  at: string;
  name: string;
  note: string | null;
  amount: number;
  balance: number;
  hold: "held" | "approved" | "blocked" | "returned" | null;
};
export type Page = { items: Payment[]; next_cursor: string | null };
export type Direction = "all" | "in" | "out";

export type Answer = {
  outcome: "answered" | "refused" | "failed";
  answer: string | null;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  error: string | null;
};

export type Edge = {
  depth: number;
  entry_id: number;
  occurred_at: string;
  from_account_id: number;
  to_account_id: number;
  sent_minor: number;
  sent_currency: string;
  payment_format: string | null;
};

export type Investigation = {
  suspicious: boolean;
  ranking: number[];
  report: { summary: string; findings: { text: string; cites: string[] }[] } | null;
  unsupported_numbers: string[];
  holders: Record<string, string>;
  graph: { nodes: { account_id: number; name: string; currency: string }[]; edges: Edge[] };
  error: string | null;
};

export type Status =
  | "matched"
  | "date_shifted"
  | "amount_off"
  | "duplicated"
  | "missing"
  | "in_transit"
  | "unknown_party"
  | "unexplained";

export type ReconResult = {
  status: Status;
  posted_on: string | null;
  bank_amount: number | null;
  description: string | null;
  party: string | null;
  ledger_day: string | null;
  ledger_amount: number | null;
  days_late: number | null;
  difference: number | null;
};

export type Reconciliation = {
  holder: string | null;
  currency: string;
  period_from: string;
  period_to: string;
  counts: Partial<Record<Status, number>>;
  results: ReconResult[];
};

export class ApiError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

type Options = { body?: unknown; token?: string; key?: string; signal?: AbortSignal };

async function call<T>(path: string, { body, token, key, signal }: Options = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      method: body ? "POST" : "GET",
      headers: {
        ...(body ? { "content-type": "application/json" } : {}),
        ...(token ? { "x-visitor": token } : {}),
        ...(key ? { "idempotency-key": key } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (e) {
    if (signal?.aborted) throw e;
    throw new ApiError("offline", "Couldn't reach the bank. Check your connection and try again.");
  }
  if (res.ok) return res.json();
  const error = (await res.json().catch(() => null))?.error;
  if (res.status === 429 && error?.code !== "daily_limit") {
    const wait = Number(res.headers.get("Retry-After"));
    const when = !wait ? "later" : wait > 90 ? "tomorrow" : `in ${wait} seconds`;
    throw new ApiError("rate_limited", `You've reached the limit for this demo. Try again ${when}.`);
  }
  if (res.status === 422)
    throw new ApiError("invalid", "The bank didn't accept that. Check what you typed and try again.");
  throw new ApiError(
    error?.code ?? "failed",
    error?.message ?? "Something went wrong at the bank. Try again in a moment.",
  );
}

// The free host sleeps when idle. Waking it as the page opens hides most of the wait.
export const wake = () => void fetch(`${BASE}/health`).catch(() => {});

const SAME = {}; // a POST with nothing to say

export const openBank = () => call<Bank & { token: string }>("/bank/visitors", { body: SAME });
export const readBank = (token: string) => call<Bank>("/bank", { token });
export const addCustomer = (token: string, key: string, name: string, kind: CustomerKind) =>
  call<{ customer_id: number }>("/bank/customers", { token, key, body: { name, kind } });
export const addSavings = (token: string, key: string, customer: number) =>
  call<{ account_id: number }>(`/bank/customers/${customer}/savings`, { token, key, body: SAME });
export const setRemoved = (token: string, customer: number, removed: boolean) =>
  call<Bank>(`/bank/customers/${customer}/${removed ? "remove" : "restore"}`, { token, body: SAME });
export const decide = (token: string, account_id: number, decision: Decision) =>
  call<Bank>("/bank/decisions", { token, body: { account_id, decision } });
export const review = (token: string, hold: number, decision: "approve" | "block") =>
  call<Bank>(`/bank/holds/${hold}`, { token, body: { decision } });
export const pay = (
  token: string,
  key: string,
  body: { from_account_id: number; to_account_id: number; amount: number; note: string | null },
) => call<{ entry_id: number; held: boolean }>("/bank/payments", { token, key, body });

export function readPayments(
  token: string,
  customer: number,
  query: { account_id?: number; direction?: Direction; search?: string; cursor?: string; limit?: number },
  signal: AbortSignal,
) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== "") q.set(k, String(v));
  return call<Page>(`/bank/customers/${customer}/payments?${q}`, { token, signal });
}

// Results that never change ship with the site (see save.mjs), so they don't wait for the API.
async function saved<T>(name: string, signal: AbortSignal, live: () => Promise<T>): Promise<T> {
  const file = await fetch(`/saved/${name}.json`, { signal }).catch(() => null);
  if (file?.ok) return file.json();
  signal.throwIfAborted();
  return live();
}

export function ask(question: string, signal: AbortSignal) {
  const live = () => call<Answer>("/agent/ask", { body: { question }, signal });
  const example = questions.indexOf(question);
  return example < 0 ? live() : saved(`answer-${example}`, signal, live);
}

export const investigate = (
  account_id: number,
  until: string,
  days: number,
  signal: AbortSignal,
) =>
  saved(`case-${account_id}`, signal, () =>
    call<Investigation>("/agent/investigate", { body: { account_id, until, days }, signal }),
  );

export const reconciliation = (id: number, signal: AbortSignal) =>
  saved(`statement-${id}`, signal, () => call<Reconciliation>(`/reconciliations/${id}`, { signal }));
