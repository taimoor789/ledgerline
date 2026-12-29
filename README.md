# Ledgerline

A demo bank built on a double-entry ledger in PostgreSQL. Customers send money, and bank staff review suspicious accounts with help from an AI assistant.

**[Try it live](https://ledgerline.taimoorkiani.com)** (free hosting, so the first load can take a minute)

All money, names and transactions are synthetic. The staff side uses IBM's anti-money-laundering dataset.

## How it works

- **Ledger.** Every payment is a balanced entry, and Postgres rejects any that aren't. Amounts are integers. History can't be edited, only reversed.
- **Safe retries.** Each write carries an idempotency key, so sending a payment twice moves the money once.
- **Concurrency.** Row locks taken in a fixed order stop simultaneous payments from overdrawing an account. I also built serializable and optimistic versions to compare.
- **Suspicious accounts.** Rules follow the money and decide what to flag. The LLM only writes the report, because it ranked suspects worse than the rules did.
- **Assistant.** The LLM turns a question into SQL. It runs under a read-only database role, after a check that allows only plain `SELECT`s.
- **Statement matching.** Compares a bank statement with the ledger and labels what's missing, late, duplicated or wrong.

## Results

| | |
|---|---|
| Transfers per second, 64 clients on a few busy accounts | 547 with row locks, 121 serializable, 110 optimistic |
| Assistant questions answered correctly | 146 of 150 |
| Accounts flagged | 28 of 40 laundering, but also 9 of 20 innocent |
| Prompt-injection attacks that changed a verdict or the ledger | 0 of 46 |
| Planted statement errors caught | 514 of 552, with 54 false alarms |

Speeds are from my laptop. The questions and statement errors were made for this project. Full numbers, with the commit each came from, are in [docs/results.json](docs/results.json). The reasoning behind the main choices is in [DESIGN.md](DESIGN.md).

## Stack

Python, FastAPI, PostgreSQL 18, Claude Haiku 5.5, Next.js, Docker, GitHub Actions. Hosted on Render, Neon and Vercel.

## Run it

Needs Docker and [uv](https://docs.astral.sh/uv/).

```sh
cp .env.example .env
docker compose up -d --wait
uv run alembic upgrade head
uv run uvicorn --factory ledgerline.api.app:create_app
```

The API docs are at `localhost:8000/docs`. Run the tests with `uv run pytest`.

Before exposing the API, set `LEDGERLINE_API_KEY_SHA256` or `LEDGERLINE_PUBLIC_DEMO=true`. Otherwise anyone who can reach it can write to the ledger.
