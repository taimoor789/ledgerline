CREATE SCHEMA bank AUTHORIZATION ledger_owner;

SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = bank;

-- One per browser. Only a hash of its token is kept, so a leaked table can't be used to sign in.
CREATE TABLE visitors (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token_hash bytea NOT NULL UNIQUE CHECK (length(token_hash) = 32),
  pay_day    date,
  payments   int NOT NULL DEFAULT 0,  -- sent on pay_day (UTC)
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Removing a customer hides it. Its payments stay in the ledger.
CREATE TABLE customers (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  visitor_id bigint NOT NULL REFERENCES visitors (id),
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
  kind       text NOT NULL CHECK (kind IN ('personal', 'business')),
  removed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX customers_visitor ON customers (visitor_id);

CREATE TABLE customer_accounts (
  account_id  bigint PRIMARY KEY REFERENCES ledger.accounts (id),
  customer_id bigint NOT NULL REFERENCES customers (id),
  kind        text NOT NULL CHECK (kind IN ('checking', 'savings')),
  UNIQUE (customer_id, kind)
);

-- Shops, landlords and employers. Shared by every visitor; nobody can see their balances.
CREATE TABLE outside_accounts (
  account_id bigint PRIMARY KEY REFERENCES ledger.accounts (id),
  key        text NOT NULL UNIQUE,
  name       text NOT NULL,
  payable    boolean NOT NULL
);

-- What a visitor decided about a flagged account. The account is in the read-only database, so
-- there's no foreign key.
CREATE TABLE decisions (
  visitor_id bigint NOT NULL REFERENCES visitors (id),
  account_id bigint NOT NULL,
  decision   text NOT NULL CHECK (decision IN ('new', 'escalated', 'fine')),
  decided_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (visitor_id, account_id)
);

-- Made-up names for the dataset's account numbers. The agent can't see them.
CREATE TABLE holders (
  account_number text PRIMARY KEY,
  name           text NOT NULL
);
CREATE UNIQUE INDEX holders_name ON holders (lower(name));

GRANT USAGE ON SCHEMA bank TO ledger_writer;
GRANT SELECT, INSERT ON visitors, customers, customer_accounts, outside_accounts, decisions
  TO ledger_writer;
GRANT UPDATE (pay_day, payments) ON visitors TO ledger_writer;
GRANT UPDATE (removed_at) ON customers TO ledger_writer;
GRANT UPDATE (decision, decided_at) ON decisions TO ledger_writer;
GRANT SELECT ON holders TO ledger_writer;

RESET ROLE;
RESET search_path;
