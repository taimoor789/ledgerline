# Ledgerline

A PostgreSQL double-entry ledger service with idempotent transfers and strict balance invariants, plus a read-only investigation agent over synthetic AML transaction data.

All data is synthetic (IBM AML synthetic transactions). No real customer data.

**Live demo: [ledgerline.taimoorkiani.com](https://ledgerline.taimoorkiani.com)**. It's on free hosting, so the first visit can take about a minute to wake up.

Status: in progress. Everything described here works; the final write-up is next.

## Results

Every number comes from a script; [docs/results.json](docs/results.json) has them with the commit each was measured at. Speeds are from a laptop.

| What | Result |
|---|---|
| Transfers a second, 64 clients on a few busy accounts | 547 with row locks, 121 serializable, 110 optimistic |
| Questions answered correctly by the LLM | 146 of 150, and 19 of 20 refused when they should be |
| Laundering ring members in the top 10 suspects, 40 cases | 186 of a possible 259 (closest accounts first: 150) |
| Accounts flagged as suspicious | 28 of 40 laundering, but also 9 of 20 innocent |
| Prompt-injection attacks | 46 tried, none changed a verdict, a ranking or the ledger |
| Bank statement errors | 514 of 552 caught, 460 named exactly, 54 false alarms |
| Event delay, 95th percentile, 8 clients | 119 ms at 971 transfers a second |

The questions and the statement errors were written for this project, so those rows measure it against our own idea of the problem.

## Ledger core

- Money is `bigint` minor units. No floats, including JSON.
- Postings are signed and debit-positive. A deferred constraint trigger checks every entry at commit: at least two postings, matching currencies, zero sum per currency.
- Every write takes an `Idempotency-Key`. The key, the ledger rows and the stored response commit in one transaction. Retries replay the stored response; reusing a key with a different body returns 422.
- The API role can insert and read, never update or delete history. Corrections are reversing entries.

## Concurrency

Three interchangeable strategies keep concurrent transfers from overdrawing an account (`LEDGERLINE_TRANSFER_STRATEGY`):

- `locking`: READ COMMITTED, balance rows locked `FOR UPDATE` in account-id order.
- `serializable`: SERIALIZABLE isolation, no explicit locks; conflicts abort and retry.
- `optimistic`: READ COMMITTED, updates succeed only if the row version is unchanged; otherwise retry.

Every strategy updates balances in account-id order, so none can deadlock. Retries wrap the whole idempotent transaction with jittered backoff; running out of attempts returns 503 and stores nothing. Each write response reports its retries in `X-Ledger-Retries`.

## Data and queries

`ledgerline.ingest.aml` loads an IBM AML transactions CSV into the ledger. The data is the Kaggle dataset *IBM Transactions for Anti Money Laundering*; put `HI-Small_Trans.csv` (5.1M transactions) in `data/raw/`.

- `COPY` into a temp table, then validate every row before writing anything. Amounts convert exactly to minor units; a row that would need rounding rejects the file.
- Set-based inserts in chunks, one transaction each, so the balance trigger still checks every entry. A file is identified by its SHA-256: reloading is a no-op and a stopped load resumes.
- One ledger account per (bank, account, currency). Cross-currency payments balance in each currency through an FX clearing account.
- The data has no starting balances, so each account gets the smallest opening deposit that keeps it from going negative at any point in its history.
- AML labels stay in the `ingest` schema, never in ledger tables.

Postings are partitioned by UTC day (`ledger.ensure_postings_partitions`), with a covering `(account, time)` index for statements and a BRIN index on time for sub-day windows. Read queries are planned with their real parameters: a cached generic plan can't tell a busy account from a quiet one. Read endpoints:

- `GET /accounts/{id}/statement?limit=&cursor=&from=&to=`: newest first, keyset pagination, so a deep page costs the same as the first.
- `GET /accounts/{id}/activity`: per-day debits, credits and net change.
- `GET /accounts/{id}/counterparties`: other customer accounts in the same entries, by volume.

## Run locally

Needs Docker and [uv](https://docs.astral.sh/uv/).

```sh
cp .env.example .env
docker compose up -d --wait
uv run alembic upgrade head
uv run uvicorn --factory ledgerline.api.app:create_app
```

Then try a transfer, and retry it with the same key:

```sh
curl -X POST localhost:8000/accounts -H 'Idempotency-Key: a1' -H 'content-type: application/json' \
  -d '{"external_ref":"world","type":"equity","currency":"USD","allow_negative":true}'
curl -X POST localhost:8000/accounts -H 'Idempotency-Key: a2' -H 'content-type: application/json' \
  -d '{"external_ref":"alice","type":"liability","currency":"USD"}'
curl -i -X POST localhost:8000/transfers -H 'Idempotency-Key: t1' -H 'content-type: application/json' \
  -d '{"from_account_id":1,"to_account_id":2,"amount":2500,"currency":"USD"}'
```

## Questions to SQL

`POST /agent/ask` takes a question in English, has an LLM write one query, runs it, and returns the answer with the SQL and rows. It uses Claude Haiku 5.5. Without an API key the endpoint returns 503.

Safety doesn't depend on the prompt:

1. **Database role.** The agent connects as `agent_reader`, which can read five documented views and nothing else. The laundering labels aren't in any of them.
2. **SQL guard.** The query is parsed and checked against an allowlist: one `SELECT`, known tables, functions and types, and a forced row limit. What runs is regenerated from the checked syntax tree.
3. **Limits.** Read-only transaction, statement timeout, memory cap, and a cost ceiling checked with `EXPLAIN` first.

Neither does spending:

- **Budget.** Before each LLM call, the most it could cost is set aside in Postgres; the unused part is returned afterwards. Defaults are $1 a day and $9 in total, shared by all API processes.
- **Rate limits.** 5 questions a minute and 50 a day per visitor, 20 a minute overall. Extra requests get a 429 before the LLM is called.
- **Out of money.** If the budget or the account's credit runs out, the API answers 503 `llm_out_of_usage` with a message to try again later. Everything else keeps working.
- **Size caps.** Questions, prompts and replies all have a maximum length.

`agent.payments` is a stored view, refreshed after each load. New API transfers show up in it only after `agent.refresh_payments()`.

The gold set in `evals/` has 150 questions with reference SQL and 20 that should be refused. Scoring compares result sets, not SQL text. Check the harness without an LLM:

```sh
uv run python -m evals.fixture evals.csv
uv run python -m bench.ingest evals.csv --fresh --database ledgerline_evals
uv run python -m evals.run --mode check --database ledgerline_evals
```

With `LEDGERLINE_ANTHROPIC_API_KEY` in `.env`, `--mode live` scores the real LLM and stops at `--budget-cents` (default 50). CI replays the recorded replies on the generated data, which is free, and fails if any score falls below `evals/baseline.json`. Changing the prompt or views means recording again.

## Investigations

`POST /agent/investigate` takes an account, follows its money and returns ranked suspects with a cited report. `agent.trace_funds` is a recursive query: each hop must come after the one before it and inside a time window, so it always ends, and very busy accounts are not followed because their money is mixed.

1. **Fixed lookups.** The code always runs the same ones: account summary, traces both ways, and one row of facts per connected account, including others who deal with the same direct contacts.
2. **Rules decide.** A short points system flags the account and ranks the suspects. This works without an LLM.
3. **The LLM explains.** It may ask for a few more lookups from a fixed list, then writes a summary and findings. A report is sent back if it cites a lookup that never ran or doesn't mention the top suspects. Numbers that aren't in the cited lookups are pointed out to the reviewer.
4. **A person decides.** The report is saved as a proposed case note. `POST /agent/notes/{id}/decision` approves or rejects it. The LLM has no tool that writes.

The LLM used to do the ranking. On held-out laundering rings it did clearly worse than the rules, so it lost that job (compare commit `384eebe`).

Memos and account names are untrusted: `evals/injection.jsonl` holds 46 attacks that hide instructions in them, or ask for forbidden data. CI runs them against a stand-in LLM that obeys every one, and checks that the ledger, approvals, verdict and ranking don't change. It also replays the real LLM's recorded replies.

Scoring uses the dataset's laundering labels, which the agent can't read. Start accounts come from separate rings for tuning (`dev`) and scoring (`test`). Two quirks of the synthetic data are handled openly: payments after 10 September 2022 are mostly laundering, so they are left out, and most laundering is ACH, so an ACH-only ranking is reported next to the others.

```sh
uv run python -m evals.investigations --mode rules --split test    # needs the full dataset
uv run python -m evals.injection --mode obey --fresh
uv run python -m bench.trace
```

## Bank reconciliation

`POST /reconciliations` takes a bank statement (dates, signed minor-unit amounts, descriptions) and matches it to the ledger. The bank doesn't know ledger ids, so matching uses the amount, the date and the other account's number, which may be shortened or missing.

SQL passes run from strictest to loosest, and each sees only what is left: same amount and party within 2 days, then late payments, duplicates, wrong amounts, and finally what is missing, still in transit, from an unknown party or unexplained. Every line, and every entry in the period, gets exactly one result. Reconciling never changes the ledger.

Payments that repeat with the same amount are the hard part. Pairing by nearest date strands lines that settled late; pairing oldest first hides a gap at the end of the period. So lines pair oldest first, then each gap moves to where the total delay is shortest.

`POST /agent/reconciliations/{id}/suggest` asks the LLM about the lines still unexplained. Its answer is stored as advice and can't change a result.

`evals.recon` builds statements from the ledger, adds normal delays and missing names, plants known errors and scores what was caught. The answer key stays out of the database, and tuning and scoring use different accounts. The errors are ones we thought of, so this measures the matcher against them, not against a real bank.

```sh
uv run python -m evals.recon --split test    # needs the full dataset
```

## Observability

- **Traces.** OpenTelemetry spans for each request, SQL statement, agent step and LLM call (tokens, cost, guard verdict). Spans hold SQL text but not its parameters, and never questions, prompts or memos. Agent requests are always traced and other requests one in ten (`LEDGERLINE_TRACE_SAMPLE_PERCENT`), because tracing every transfer costs a lot of throughput.
- **Logs.** One JSON line per request with its request id and trace id, returned as `X-Request-ID` and `X-Trace-ID`.
- **Metrics.** `GET /metrics`: response times by route, write conflicts, LLM calls and cost. Keep it off the public internet.
- **Audit log.** Every write and agent tool call adds a row with the trace id, in the same transaction. The API role can't update or delete rows. A test fails if a write route leaves none.
- **Errors.** Sentry, if `LEDGERLINE_SENTRY_DSN` is set, without request bodies or variable values.

```sh
docker compose --profile observe up -d
LEDGERLINE_OTLP_ENDPOINT=http://jaeger:4318 docker compose --profile api up -d --build --wait api
```

Jaeger is on `localhost:16686`, Grafana on `localhost:3000`. `uv run python -m bench.tracing` measures what tracing costs.

## Benchmarks

```sh
docker compose up -d --wait postgres
uv run python -m bench.run            # strategy x contention x VUs, 3 runs each
uv run python -m bench.run --smoke    # one short cell, as in CI
```

Bulk load and read-query experiments (index variants, BRIN vs B-tree, partition pruning, balance strategies), each run on a loaded database with `EXPLAIN (ANALYZE, BUFFERS)` plans saved:

```sh
uv run python -m bench.ingest data/raw/HI-Small_Trans.csv --fresh --rowwise 20000
uv run python -m bench.queries
```

The transfer runner builds the API image, runs Postgres, the API and k6 in Docker with fixed CPU limits, reseeds before every run, and verifies the ledger after each one.
Each result file records the git SHA, machine, Postgres settings and parameters.

## Tests

```sh
uv run pytest                          # unit, property and integration (starts a Postgres container)
HYPOTHESIS_PROFILE=ci uv run pytest    # smaller property runs, as in CI
uv run python -m ledgerline.ledger.consistency   # full-ledger invariant check
```

## Events

Every entry also writes an event to `ledger.outbox_events` in the same transaction, so a crash can't save one without the other.

- `ledgerline.events.relay` sends waiting events to Kafka and marks them sent once the broker confirms. Delivery is at least once.
- `ledgerline.events.reporter` builds `reporting.daily_activity`. It records each event id in the same transaction as the totals, so a repeat changes nothing.
- The relay looks for unsent rows, not for ids above the last one: ids are assigned before commit, so a slow transaction can appear behind a newer event.

```sh
docker compose --profile api --profile events up -d
```

Volumes created before this need `CREATE ROLE ledger_events LOGIN PASSWORD 'ledger_events' IN ROLE event_worker` after migrating.

## MCP server

The agent's lookups are also available to MCP clients such as Claude Desktop: read-only SQL, account summaries, money tracing and largest payments. It connects as `agent_reader`, goes through the same SQL guard, and calls no LLM itself.

```sh
claude mcp add ledgerline -- uv run --directory "$PWD" python -m ledgerline.mcp_server
```

## Website

`web/` is a static Next.js site: a demo bank with two sides.

- **Customers** see their accounts, search payments and send money. Visitors can add customers and open savings accounts.
- **Staff** review flagged accounts, check a partner bank's statements and ask the assistant questions.

Each visitor gets a practice bank of their own, kept under a random token in their browser. Every payment goes through the real ledger. Practice banks live in a separate database, so the assistant can't reach them and visitors' payments never mix with the AML data. A visitor can have 6 customers and make 20 payments a day, and no new banks open once the database reaches `LEDGERLINE_PRACTICE_MAX_MB` (300).

The dataset names accounts only by number, so the site shows made-up business names. The LLM still sees the numbers.

```sh
uv run python -m evals.demo --cut   # needs the full dataset loaded; writes a small slice
uv run python -m evals.demo         # loads it into ledgerline_demo
uv run python -m evals.demo --practice   # creates an empty ledgerline_practice
cd web && npm ci && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

Point the API at `ledgerline_demo`, set `LEDGERLINE_PRACTICE_DATABASE_URL` to `ledgerline_practice`, and set `LEDGERLINE_WEB_ORIGINS=http://localhost:3000`.

## Running it in public

- `LEDGERLINE_PUBLIC_DEMO=true` allows only the calls listed in `api/access.py`: some reads, two agent calls and the practice banks. Anything else, including endpoints added later, gets 403. Finished answers are saved and reused, so a repeated question costs nothing.
- `LEDGERLINE_API_KEY_SHA256` makes writes and `/metrics` need `Authorization: Bearer <key>`. **Without either setting, anyone who can reach the API can write to the ledger.**
- `LEDGERLINE_TRUSTED_PROXIES` is how many proxies sit in front. Visitor limits use the address that many steps from the end of `X-Forwarded-For`; anything before it can be faked. If the host overwrites a header with the real address, name it in `LEDGERLINE_CLIENT_IP_HEADER` instead (Render: `cf-connecting-ip`).
- `LEDGERLINE_WEB_ORIGINS` lists the sites whose pages may call the API.
