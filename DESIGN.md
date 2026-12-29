# Design

```mermaid
flowchart LR
  B[Browser] --> S[Next.js site<br/>Vercel]
  B --> A[FastAPI<br/>Render]
  A -->|insert and read| P[(Practice banks<br/>Neon)]
  A -->|insert and read| L[(Ledger, AML data<br/>Neon)]
  A -->|read-only role| L
  A --> C[Claude Haiku]
```

The site is static files. Everything else goes through one API to two Postgres databases: one holds the AML data that staff review, the other holds each visitor's practice bank.

## Money

Amounts are `bigint` in the smallest unit (cents). Floats can't store most decimal amounts exactly, so they appear nowhere, including the JSON.

Each payment is one entry with two or more postings that add up to zero in each currency. A trigger checks this when the transaction commits, because halfway through, with one side written, an entry never balances. The check lives in the database so that a bug in the API can't get around it.

The API's database role can insert and read postings but not update or delete them. A mistake is fixed by posting the reverse.

Balances could always be summed from postings, but that took 15.7 ms on the busiest account against 0.3 ms for reading a stored balance. I keep a balance table, update it in the same transaction, and have a checker that recomputes every balance from history.

## Sending a payment once

A client that times out will retry. Each write carries an idempotency key, and the key, the payment and the response are saved in one transaction. A retry gets the saved response back. If two copies arrive together, the second waits on the unique index until the first finishes. Using a key again with a different body is an error.

## Concurrent payments

Two payments from one account can both see enough money and overdraw it. I built three fixes and measured them with 64 clients on a few busy accounts:

| | Successful transfers per second |
|---|---|
| Lock the balance rows | 547 |
| `SERIALIZABLE`, retry on conflict | 121 |
| Version check, retry on conflict | 110 |

Locking won because waiting is cheaper than redoing work. The cost is a queue: the slowest 1% took about half a second. Rows are always locked in account-id order, so two payments can't deadlock. When load is spread over many accounts, the version check is about as fast.

## Size

The full dataset is 5.1 million transactions and 10.8 million postings, partitioned by day. An index on account and time took the busiest account's statement to 1 ms, from 359 ms with no index. Statements page by "after this row" instead of "skip N rows", so deep pages stay fast.

## The LLM

The LLM is treated as an untrusted user. For questions, it writes SQL that runs under a role that can read five views and nothing else, after a parser accepts only a single `SELECT` using known tables and functions. There are limits on time, rows, memory and spending.

For suspicious accounts, I first had the LLM rank the suspects. On accounts kept aside for testing, it put 85 ring members in the top ten lists and simple rules put 186 (2 of the LLM's 60 runs didn't finish). So the rules now decide and the LLM writes the explanation. A trick message hidden in a payment can at worst affect the wording.

Prompts are tested in CI against recorded replies, which costs nothing and fails if a score drops.

## Limits

- The rules flag 9 of 20 innocent accounts. They're a starting point for a person, not a decision.
- The test questions and statement errors were written for this project, so real ones would likely score lower.
- One very busy account is still a queue. The next step would be splitting its balance into several rows.
- Free hosting sleeps, so the first visit is slow.
