SET LOCAL ROLE ledger_owner;
-- The public demo's data never changes, so a repeated question can reuse its first answer.
CREATE TABLE ledger.saved_answers (
  kind       text NOT NULL,
  input      text NOT NULL,
  body       json NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (kind, input)
);
GRANT SELECT, INSERT ON ledger.saved_answers TO ledger_writer;
RESET ROLE;
