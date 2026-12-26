DROP INDEX ledger.audit_log_trace;
DROP TABLE ledger.recon_notes, ledger.recon_results, ledger.bank_statement_lines,
  ledger.bank_statements;
DELETE FROM ledger.agent_runs WHERE kind = 'reconcile';
ALTER TABLE ledger.agent_runs
  DROP CONSTRAINT agent_runs_kind_check,
  ADD CONSTRAINT agent_runs_kind_check CHECK (kind IN ('ask', 'investigate', 'tool'));
DROP EXTENSION btree_gist;
