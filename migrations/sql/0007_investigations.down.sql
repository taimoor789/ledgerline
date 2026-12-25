DROP TABLE ledger.case_notes;
DROP TABLE ledger.cases;

DELETE FROM ledger.agent_runs WHERE kind = 'tool';
DELETE FROM ledger.agent_runs WHERE kind = 'investigate';
ALTER TABLE ledger.agent_runs
  DROP CONSTRAINT agent_runs_parent_check,
  DROP COLUMN parent_id,
  DROP CONSTRAINT agent_runs_kind_check,
  ADD CONSTRAINT agent_runs_kind_check CHECK (kind IN ('ask')),
  ALTER COLUMN model SET NOT NULL;

DROP FUNCTION agent.trace_funds(bigint, text, int, interval, bigint, timestamptz, timestamptz,
  int, int);
DROP INDEX agent.payments_from, agent.payments_to;
CREATE INDEX payments_from ON agent.payments (from_account_id);
CREATE INDEX payments_to ON agent.payments (to_account_id);
