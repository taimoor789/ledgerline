-- Source-data bookkeeping, kept out of the ledger schema.
CREATE SCHEMA ingest AUTHORIZATION ledger_owner;

SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = ledger;

-- Minor-unit exponent per currency. JPY is 0 in ISO 4217, but the IBM data has
-- fractional yen, so 2 keeps every amount exact. BTC uses satoshis.
CREATE TABLE currencies (
  code     char(3) PRIMARY KEY CHECK (code ~ '^[A-Z]{3}$'),
  exponent smallint NOT NULL CHECK (exponent BETWEEN 0 AND 8)
);

INSERT INTO currencies (code, exponent) VALUES
  ('AUD', 2), ('BRL', 2), ('BTC', 8), ('CAD', 2), ('CHF', 2), ('CNY', 2), ('EUR', 2),
  ('GBP', 2), ('ILS', 2), ('INR', 2), ('JPY', 2), ('MXN', 2), ('RUB', 2), ('SAR', 2),
  ('USD', 2);

ALTER TABLE accounts ADD CONSTRAINT accounts_currency_fkey
  FOREIGN KEY (currency) REFERENCES currencies (code);

-- Statements read (account, time) newest first; INCLUDE allows index-only scans.
DROP INDEX postings_account_time;
CREATE INDEX postings_account_statement
  ON postings (account_id, effective_at DESC, id DESC) INCLUDE (amount, entry_id);

-- Daily partitions, UTC day boundaries. Rows outside any range land in postings_default.
-- SECURITY DEFINER so the writer can add partitions without owning the table.
CREATE FUNCTION ensure_postings_partitions(p_from date, p_to date) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ledger, pg_temp AS $$
DECLARE
  d       date;
  created int := 0;
BEGIN
  IF p_to < p_from OR p_to - p_from > 400 THEN
    RAISE EXCEPTION 'bad partition range % to %', p_from, p_to USING ERRCODE = '22023';
  END IF;
  FOR d IN SELECT generate_series(p_from, p_to, interval '1 day')::date LOOP
    IF to_regclass(format('ledger.postings_%s', to_char(d, 'YYYYMMDD'))) IS NULL THEN
      EXECUTE format(
        'CREATE TABLE ledger.%I PARTITION OF ledger.postings FOR VALUES FROM (%L) TO (%L)',
        'postings_' || to_char(d, 'YYYYMMDD'),
        to_char(d, 'YYYY-MM-DD') || ' 00:00+00', to_char(d + 1, 'YYYY-MM-DD') || ' 00:00+00');
      created := created + 1;
    END IF;
  END LOOP;
  RETURN created;
END $$;

REVOKE ALL ON FUNCTION ensure_postings_partitions(date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ensure_postings_partitions(date, date) TO ledger_writer;
GRANT SELECT ON currencies TO ledger_writer;
-- Bulk ingest reserves entry ids up front.
GRANT USAGE ON SEQUENCE journal_entries_id_seq TO ledger_writer;

SET LOCAL search_path = ingest;

CREATE TABLE files (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  sha256     text NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  name       text NOT NULL,
  rows       bigint NOT NULL,
  stage      text NOT NULL DEFAULT 'accounts'
             CHECK (stage IN ('accounts', 'opening', 'transactions', 'done')),
  rows_done  bigint NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One row per source transaction. is_laundering is the label: never expose it to the agent.
CREATE TABLE aml_transactions (
  file_id        bigint NOT NULL REFERENCES files (id),
  source_row     bigint NOT NULL,
  entry_id       bigint NOT NULL UNIQUE REFERENCES ledger.journal_entries (id),
  payment_format text NOT NULL,
  is_laundering  boolean NOT NULL,
  PRIMARY KEY (file_id, source_row)
);

-- The data has no starting balances; each account is funded with the least amount
-- that keeps it from going negative at any point in its history.
CREATE TABLE opening_balances (
  file_id    bigint NOT NULL REFERENCES files (id),
  account_id bigint NOT NULL REFERENCES ledger.accounts (id),
  entry_id   bigint NOT NULL UNIQUE REFERENCES ledger.journal_entries (id),
  amount     bigint NOT NULL CHECK (amount > 0),
  PRIMARY KEY (file_id, account_id)
);

GRANT USAGE ON SCHEMA ingest TO ledger_writer;
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA ingest TO ledger_writer;
GRANT UPDATE (stage, rows_done, updated_at) ON files TO ledger_writer;

RESET ROLE;
RESET search_path;
