SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = ledger;

-- One row per UTC day, including money set aside for calls in flight.
CREATE TABLE llm_spend (
  day       date PRIMARY KEY,
  micro_usd bigint NOT NULL CHECK (micro_usd >= 0)
);
GRANT SELECT, INSERT, UPDATE ON llm_spend TO ledger_writer;

CREATE TABLE question_counts (
  bucket       text NOT NULL,
  seconds      int NOT NULL,
  window_start timestamptz NOT NULL,
  hits         int NOT NULL,
  PRIMARY KEY (bucket, seconds, window_start)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON question_counts TO ledger_writer;

RESET ROLE;
RESET search_path;
