// Closed-loop load: each VU sends the next transfer when the previous one returns.
import http from "k6/http";
import exec from "k6/execution";
import { Counter, Trend } from "k6/metrics";

const BASE = __ENV.BASE_URL || "http://api:8000";
const FIRST = Number(__ENV.FIRST_ID || 2);
const N = Number(__ENV.ACCOUNTS || 1000);
const HOT = __ENV.CONTENTION === "hot";
const RUN = __ENV.RUN_ID || "run";

export const options = {
  scenarios: {
    load: {
      executor: "constant-vus",
      vus: Number(__ENV.VUS || 1),
      duration: __ENV.DURATION || "30s",
    },
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max", "count"],
  discardResponseBodies: true,
};

const ok = new Counter("transfers_ok");
const rejected = new Counter("transfers_409");
const contention = new Counter("transfers_503");
const failed = new Counter("transfers_other");
const latencyOk = new Trend("latency_ok", true);
const retries = {
  serialization: new Counter("retries_serialization"),
  deadlock: new Counter("retries_deadlock"),
  version: new Counter("retries_version"),
};

function pick() {
  if (HOT) {
    // Every transfer pays into one account: its balance row is the hot spot.
    return [FIRST + 1 + Math.floor(Math.random() * (N - 1)), FIRST];
  }
  const src = FIRST + Math.floor(Math.random() * N);
  let dst = src;
  while (dst === src) dst = FIRST + Math.floor(Math.random() * N);
  return [src, dst];
}

export default function () {
  const [src, dst] = pick();
  const key = `${RUN}-${exec.vu.idInTest}-${exec.vu.iterationInScenario}`;
  const res = http.post(
    `${BASE}/transfers`,
    JSON.stringify({ from_account_id: src, to_account_id: dst, amount: 1, currency: "USD" }),
    { headers: { "Content-Type": "application/json", "Idempotency-Key": key } },
  );

  if (res.status === 201) {
    ok.add(1);
    latencyOk.add(res.timings.duration);
  } else if (res.status === 409) rejected.add(1);
  else if (res.status === 503) contention.add(1);
  else failed.add(1);

  const header = res.headers["X-Ledger-Retries"] || "";
  for (const pair of header.split(",")) {
    const [reason, count] = pair.split("=");
    if (retries[reason]) retries[reason].add(Number(count));
  }
}

export function handleSummary(data) {
  return { [__ENV.SUMMARY_PATH || "/out/summary.json"]: JSON.stringify(data) };
}
