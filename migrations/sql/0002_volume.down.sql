SET LOCAL ROLE ledger_owner;

DROP SCHEMA ingest CASCADE;

DO $$
DECLARE
  p regclass;
BEGIN
  FOR p IN
    SELECT inhrelid::regclass FROM pg_inherits
    WHERE inhparent = 'ledger.postings'::regclass AND inhrelid <> 'ledger.postings_default'::regclass
  LOOP
    EXECUTE format('DROP TABLE %s', p);
  END LOOP;
END $$;

DROP FUNCTION ledger.ensure_postings_partitions(date, date);
DROP INDEX ledger.postings_account_statement;
CREATE INDEX postings_account_time ON ledger.postings (account_id, effective_at DESC);
ALTER TABLE ledger.accounts DROP CONSTRAINT accounts_currency_fkey;
DROP TABLE ledger.currencies;
REVOKE USAGE ON SEQUENCE ledger.journal_entries_id_seq FROM ledger_writer;

RESET ROLE;
