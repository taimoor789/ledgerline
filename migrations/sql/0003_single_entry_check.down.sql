SET LOCAL ROLE ledger_owner;

-- Restores the 0001 bodies.
CREATE OR REPLACE FUNCTION ledger.assert_entry_valid(p_entry_id bigint) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  v_effective timestamptz;
  v_count     int;
  v_currency  text;
BEGIN
  SELECT effective_at INTO v_effective FROM ledger.journal_entries WHERE id = p_entry_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'entry % does not exist', p_entry_id USING ERRCODE = '23503';
  END IF;

  SELECT count(*) INTO v_count
  FROM ledger.postings
  WHERE entry_id = p_entry_id AND effective_at = v_effective;
  IF v_count < 2 THEN
    RAISE EXCEPTION 'entry % has % postings, needs at least 2', p_entry_id, v_count
      USING ERRCODE = '23514';
  END IF;

  IF EXISTS (
    SELECT 1
    FROM ledger.postings p
    LEFT JOIN ledger.accounts a ON a.id = p.account_id
    WHERE p.entry_id = p_entry_id AND p.effective_at = v_effective
      AND (a.id IS NULL OR a.currency <> p.currency)
  ) THEN
    RAISE EXCEPTION 'entry % has a posting with a missing account or wrong currency', p_entry_id
      USING ERRCODE = '23514';
  END IF;

  SELECT currency INTO v_currency
  FROM ledger.postings
  WHERE entry_id = p_entry_id AND effective_at = v_effective
  GROUP BY currency
  HAVING sum(amount) <> 0
  LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'entry % does not balance in %', p_entry_id, v_currency
      USING ERRCODE = '23514';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION ledger.check_posting() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.effective_at IS DISTINCT FROM
     (SELECT effective_at FROM ledger.journal_entries WHERE id = NEW.entry_id) THEN
    RAISE EXCEPTION 'posting % effective_at differs from entry %', NEW.id, NEW.entry_id
      USING ERRCODE = '23514';
  END IF;
  PERFORM ledger.assert_entry_valid(NEW.entry_id);
  RETURN NULL;
END $$;

RESET ROLE;
