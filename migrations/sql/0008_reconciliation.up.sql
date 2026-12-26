-- Lets one constraint compare an account id and a date range.
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;

SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = ledger, public;

CREATE TABLE bank_statements (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  account_id  bigint NOT NULL REFERENCES accounts (id),
  period_from date NOT NULL,
  period_to   date NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (period_to >= period_from),
  -- A day can only be reconciled once per account.
  CONSTRAINT bank_statements_no_overlap EXCLUDE USING gist (
    account_id WITH =, daterange(period_from, period_to, '[]') WITH &&)
);

-- Amounts are signed from the account holder's side: positive is money in.
CREATE TABLE bank_statement_lines (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  statement_id bigint NOT NULL REFERENCES bank_statements (id),
  line_no      int NOT NULL,
  posted_on    date NOT NULL,
  amount       bigint NOT NULL CHECK (amount <> 0),
  description  text NOT NULL,
  UNIQUE (statement_id, line_no)
);

CREATE TABLE recon_results (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  statement_id bigint NOT NULL REFERENCES bank_statements (id),
  line_id      bigint UNIQUE REFERENCES bank_statement_lines (id),
  entry_id     bigint REFERENCES journal_entries (id),
  duplicate_of bigint REFERENCES bank_statement_lines (id),
  status       text NOT NULL,
  days_late    int,
  difference   bigint,  -- bank minus ledger
  UNIQUE (statement_id, entry_id),
  CHECK (CASE
    WHEN status IN ('matched', 'date_shifted', 'amount_off')
      THEN num_nonnulls(line_id, entry_id, days_late, difference) = 4 AND duplicate_of IS NULL
    WHEN status IN ('missing', 'in_transit')
      THEN entry_id IS NOT NULL AND line_id IS NULL AND duplicate_of IS NULL
    WHEN status = 'duplicated'
      THEN line_id IS NOT NULL AND entry_id IS NULL AND duplicate_of IS NOT NULL
    WHEN status IN ('unknown_party', 'unexplained')
      THEN line_id IS NOT NULL AND entry_id IS NULL AND duplicate_of IS NULL
    ELSE false END)
);
CREATE INDEX recon_results_entry ON recon_results (entry_id) WHERE entry_id IS NOT NULL;

GRANT SELECT, INSERT ON bank_statements, bank_statement_lines, recon_results TO ledger_writer;

ALTER TABLE agent_runs
  DROP CONSTRAINT agent_runs_kind_check,
  ADD CONSTRAINT agent_runs_kind_check CHECK (kind IN ('ask', 'investigate', 'reconcile', 'tool'));

-- What the LLM thinks about the leftovers. Advice only: results never change.
CREATE TABLE recon_notes (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  statement_id bigint NOT NULL REFERENCES bank_statements (id),
  run_id       bigint NOT NULL UNIQUE REFERENCES agent_runs (id),
  body         jsonb NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON recon_notes TO ledger_writer;

CREATE INDEX audit_log_trace ON audit_log (trace_id) WHERE trace_id IS NOT NULL;

RESET ROLE;
RESET search_path;
