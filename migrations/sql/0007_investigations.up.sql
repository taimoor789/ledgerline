SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = agent;

-- Each hop looks up one account in one time range.
DROP INDEX payments_from, payments_to;
CREATE INDEX payments_from ON payments (from_account_id, occurred_at);
CREATE INDEX payments_to ON payments (to_account_id, occurred_at);

-- Follows money out of an account ('out') or back to where it came from ('in').
-- A hop must come after the one before it, within p_window: money can't leave before it
-- arrives. Time only moves one way, so this always ends, even when money goes in circles.
-- UNION drops repeated payments, so the work grows with payments reached, not with paths.
CREATE FUNCTION trace_funds(
  p_account    bigint,
  p_direction  text,
  p_depth      int,
  p_window     interval,
  p_min_amount bigint,       -- minor units of the paying account's currency
  p_from       timestamptz,
  p_until      timestamptz,
  p_fanout     int,          -- busier accounts are not followed: their money is mixed
  p_first      int           -- the start account's largest payments, at most this many
) RETURNS TABLE (
  depth int, entry_id bigint, occurred_at timestamptz, from_account_id bigint,
  to_account_id bigint, sent_minor bigint, sent_currency char(3), received_minor bigint,
  received_currency char(3), payment_format text, returns_to_start boolean
)
LANGUAGE plpgsql STABLE SET search_path = agent, pg_temp AS $$
#variable_conflict use_column
BEGIN
  IF p_depth NOT BETWEEN 1 AND 5 OR p_fanout NOT BETWEEN 1 AND 200
     OR p_first NOT BETWEEN 1 AND 500 OR p_window <= interval '0' THEN
    RAISE EXCEPTION 'trace limits out of range' USING ERRCODE = '22023';
  END IF;

  IF p_direction = 'out' THEN
    RETURN QUERY
    WITH RECURSIVE t AS (
      (SELECT 1 AS hop, p.* FROM payments p
       WHERE p.from_account_id = p_account AND p.to_account_id <> p_account
         AND p.occurred_at >= p_from AND p.occurred_at < p_until
         AND p.sent_minor >= p_min_amount
       ORDER BY p.sent_minor DESC, p.entry_id LIMIT p_first)
      UNION
      SELECT t.hop + 1, n.entry_id, n.occurred_at, n.payment_format, n.from_account_id,
             n.to_account_id, n.sent_minor, n.sent_currency, n.received_minor, n.received_currency
      FROM t CROSS JOIN LATERAL (
        SELECT x.*, count(*) OVER () AS fan FROM (
          SELECT * FROM payments p
          WHERE p.from_account_id = t.to_account_id AND p.to_account_id <> t.to_account_id
            AND p.occurred_at > t.occurred_at AND p.occurred_at <= t.occurred_at + p_window
            AND p.occurred_at < p_until AND p.sent_minor >= p_min_amount
          LIMIT p_fanout + 1) x) n
      WHERE t.hop < p_depth AND t.to_account_id <> p_account AND n.fan <= p_fanout
    )
    SELECT min(t.hop), t.entry_id, t.occurred_at, t.from_account_id, t.to_account_id, t.sent_minor,
           t.sent_currency, t.received_minor, t.received_currency, t.payment_format,
           t.to_account_id = p_account
    FROM t GROUP BY 2, 3, 4, 5, 6, 7, 8, 9, 10
    ORDER BY 1, 3, 2, 4, 5;
  ELSIF p_direction = 'in' THEN
    RETURN QUERY
    WITH RECURSIVE t AS (
      (SELECT 1 AS hop, p.* FROM payments p
       WHERE p.to_account_id = p_account AND p.from_account_id <> p_account
         AND p.occurred_at >= p_from AND p.occurred_at < p_until
         AND p.sent_minor >= p_min_amount
       ORDER BY p.received_minor DESC, p.entry_id LIMIT p_first)
      UNION
      SELECT t.hop + 1, n.entry_id, n.occurred_at, n.payment_format, n.from_account_id,
             n.to_account_id, n.sent_minor, n.sent_currency, n.received_minor, n.received_currency
      FROM t CROSS JOIN LATERAL (
        SELECT x.*, count(*) OVER () AS fan FROM (
          SELECT * FROM payments p
          WHERE p.to_account_id = t.from_account_id AND p.from_account_id <> t.from_account_id
            AND p.occurred_at < t.occurred_at AND p.occurred_at >= t.occurred_at - p_window
            AND p.occurred_at >= p_from AND p.sent_minor >= p_min_amount
          LIMIT p_fanout + 1) x) n
      WHERE t.hop < p_depth AND t.from_account_id <> p_account AND n.fan <= p_fanout
    )
    SELECT min(t.hop), t.entry_id, t.occurred_at, t.from_account_id, t.to_account_id, t.sent_minor,
           t.sent_currency, t.received_minor, t.received_currency, t.payment_format,
           t.from_account_id = p_account
    FROM t GROUP BY 2, 3, 4, 5, 6, 7, 8, 9, 10
    ORDER BY 1, 3, 2, 4, 5;
  ELSE
    RAISE EXCEPTION 'direction must be out or in' USING ERRCODE = '22023';
  END IF;
END $$;

REVOKE ALL ON FUNCTION trace_funds(bigint, text, int, interval, bigint, timestamptz, timestamptz,
  int, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION trace_funds(bigint, text, int, interval, bigint, timestamptz, timestamptz,
  int, int) TO agent_reader;

SET LOCAL search_path = ledger;

-- An investigation is one run, and each lookup it made is a child run.
ALTER TABLE agent_runs
  DROP CONSTRAINT agent_runs_kind_check,
  ADD CONSTRAINT agent_runs_kind_check CHECK (kind IN ('ask', 'investigate', 'tool')),
  ADD COLUMN parent_id bigint REFERENCES agent_runs (id),
  ADD CONSTRAINT agent_runs_parent_check CHECK ((kind = 'tool') = (parent_id IS NOT NULL)),
  ALTER COLUMN model DROP NOT NULL;
CREATE INDEX agent_runs_parent ON agent_runs (parent_id) WHERE parent_id IS NOT NULL;

CREATE TABLE cases (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  seed_account_id bigint NOT NULL REFERENCES accounts (id),
  run_id          bigint NOT NULL UNIQUE REFERENCES agent_runs (id),
  created_at      timestamptz NOT NULL DEFAULT now()
);

-- The agent only proposes. A note counts once a person approves it.
CREATE TABLE case_notes (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  case_id       bigint NOT NULL REFERENCES cases (id),
  body          jsonb NOT NULL,
  cited_run_ids bigint[] NOT NULL,
  status        text NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed', 'approved', 'rejected')),
  decided_by    text,
  decided_at    timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  CHECK ((status = 'proposed') = (decided_by IS NULL AND decided_at IS NULL))
);
CREATE INDEX case_notes_case ON case_notes (case_id);

GRANT SELECT, INSERT ON cases, case_notes TO ledger_writer;
GRANT UPDATE (status, decided_by, decided_at) ON case_notes TO ledger_writer;

RESET ROLE;
RESET search_path;
