SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = bank;

-- A large payment waits here until staff decide. Its money sits in the 'held' outside account.
CREATE TABLE holds (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  visitor_id      bigint NOT NULL REFERENCES visitors (id),
  from_account_id bigint NOT NULL REFERENCES ledger.accounts (id),
  to_account_id   bigint NOT NULL REFERENCES ledger.accounts (id),
  amount          bigint NOT NULL CHECK (amount > 0),
  note            text,
  -- What the sender had done before, for the reviewer.
  largest_before  bigint NOT NULL,
  paid_before     int NOT NULL,
  status          text NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'approved', 'blocked')),
  entry_id        bigint NOT NULL UNIQUE REFERENCES ledger.journal_entries (id),
  result_entry_id bigint UNIQUE REFERENCES ledger.journal_entries (id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  decided_at      timestamptz,
  CHECK ((status = 'held') = (result_entry_id IS NULL)),
  CHECK ((status = 'held') = (decided_at IS NULL))
);
CREATE INDEX holds_visitor ON holds (visitor_id, id);

GRANT SELECT, INSERT ON holds TO ledger_writer;
GRANT UPDATE (status, result_entry_id, decided_at) ON holds TO ledger_writer;

RESET ROLE;
RESET search_path;
