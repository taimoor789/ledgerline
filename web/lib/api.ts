const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Answer = {
  outcome: "answered" | "refused" | "failed";
  answer: string | null;
  sql: string | null;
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
  case_id: number | null;
  suspicious: boolean;
  ranking: number[];
  report: { summary: string; findings: { text: string; cites: string[] }[] } | null;
  unsupported_numbers: string[];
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
  line_no: number | null;
  posted_on: string | null;
  bank_amount: number | null;
  description: string | null;
  entry_id: number | null;
  ledger_day: string | null;
  ledger_amount: number | null;
  duplicate_of_line: number | null;
  days_late: number | null;
  difference: number | null;
};

export type Reconciliation = {
  statement_id: number;
  account_id: number;
  currency: string;
  period_from: string;
  period_to: string;
  counts: Partial<Record<Status, number>>;
  results: ReconResult[];
};

async function call<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      method: body ? "POST" : "GET",
      headers: body ? { "content-type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (e) {
    if (signal?.aborted) throw e;
    throw new Error("Couldn't reach the server. Check your connection and try again.");
  }
  if (res.ok) return res.json();
  const error = (await res.json().catch(() => null))?.error;
  if (res.status === 429) {
    const wait = Number(res.headers.get("Retry-After"));
    const when = !wait ? "later" : wait > 90 ? "tomorrow" : `in ${wait} seconds`;
    throw new Error(`You've reached the limit for this demo. Try again ${when}.`);
  }
  if (res.status === 422) throw new Error("The server didn't accept that input. Check it and try again.");
  throw new Error(error?.message ?? "Something went wrong on the server. Try again in a moment.");
}

export const ask = (question: string, signal: AbortSignal) =>
  call<Answer>("/agent/ask", { question }, signal);

export const investigate = (
  account_id: number,
  until: string,
  days: number,
  signal: AbortSignal,
) => call<Investigation>("/agent/investigate", { account_id, until, days }, signal);

export const reconciliation = (id: number, signal: AbortSignal) =>
  call<Reconciliation>(`/reconciliations/${id}`, undefined, signal);
