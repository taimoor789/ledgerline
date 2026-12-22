SET LOCAL ROLE ledger_owner;

-- Same rules as 0001, one pass over the entry's postings instead of three queries.
CREATE OR REPLACE FUNCTION ledger.assert_entry_valid(p_entry_id bigint) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  v_effective  timestamptz;
  v_count      bigint;
  v_bad        bigint;
  v_unbalanced text;
BEGIN
  SELECT effective_at INTO v_effective FROM ledger.journal_entries WHERE id = p_entry_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'entry % does not exist', p_entry_id USING ERRCODE = '23503';
  END IF;

  SELECT coalesce(sum(n), 0), coalesce(sum(bad), 0), min(currency) FILTER (WHERE total <> 0)
  INTO v_count, v_bad, v_unbalanced
  FROM (
    SELECT p.currency, count(*) AS n, sum(p.amount) AS total,
           count(*) FILTER (WHERE a.id IS NULL OR a.currency <> p.currency) AS bad
    FROM ledger.postings p
    LEFT JOIN ledger.accounts a ON a.id = p.account_id
    WHERE p.entry_id = p_entry_id AND p.effective_at = v_effective
    GROUP BY p.currency
  ) g;

  IF v_count < 2 THEN
    RAISE EXCEPTION 'entry % has % postings, needs at least 2', p_entry_id, v_count
      USING ERRCODE = '23514';
  END IF;
  IF v_bad > 0 THEN
    RAISE EXCEPTION 'entry % has a posting with a missing account or wrong currency', p_entry_id
      USING ERRCODE = '23514';
  END IF;
  IF v_unbalanced IS NOT NULL THEN
    RAISE EXCEPTION 'entry % does not balance in %', p_entry_id, v_unbalanced
      USING ERRCODE = '23514';
  END IF;
END $$;

-- A posting inserted in the same (sub)transaction as its entry is covered by the entry's
-- own deferred check, which runs once at commit. Any other posting re-checks its entry.
CREATE OR REPLACE FUNCTION ledger.check_posting() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_effective    timestamptz;
  v_entry_xmin   xid;
  v_posting_xmin xid;
BEGIN
  SELECT effective_at, xmin INTO v_effective, v_entry_xmin
  FROM ledger.journal_entries WHERE id = NEW.entry_id;
  IF NEW.effective_at IS DISTINCT FROM v_effective THEN
    RAISE EXCEPTION 'posting % effective_at differs from entry %', NEW.id, NEW.entry_id
      USING ERRCODE = '23514';
  END IF;
  SELECT xmin INTO v_posting_xmin
  FROM ledger.postings WHERE id = NEW.id AND effective_at = NEW.effective_at;
  IF v_posting_xmin = v_entry_xmin THEN
    RETURN NULL;
  END IF;
  PERFORM ledger.assert_entry_valid(NEW.entry_id);
  RETURN NULL;
END $$;

RESET ROLE;
