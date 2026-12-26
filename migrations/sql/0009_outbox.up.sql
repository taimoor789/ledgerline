DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'event_worker') THEN
    CREATE ROLE event_worker NOLOGIN;
  END IF;
END $$;

CREATE SCHEMA reporting AUTHORIZATION ledger_owner;

SET LOCAL ROLE ledger_owner;
SET LOCAL search_path = ledger;

-- Written in the same transaction as the entry it describes.
CREATE TABLE outbox_events (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  topic        text NOT NULL,
  key          text NOT NULL,
  payload      jsonb NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  published_at timestamptz
);
-- Holds only the backlog, so finding work stays fast however many events were ever sent.
CREATE INDEX outbox_events_unsent ON outbox_events (id) WHERE published_at IS NULL;
CREATE INDEX outbox_events_sent ON outbox_events (published_at) WHERE published_at IS NOT NULL;

GRANT INSERT ON outbox_events TO ledger_writer;
GRANT USAGE ON SCHEMA ledger TO event_worker;
GRANT SELECT, DELETE ON outbox_events TO event_worker;
GRANT UPDATE (published_at) ON outbox_events TO event_worker;

SET LOCAL search_path = reporting;

-- Every event already counted. Delivery can repeat, so the reporter checks here first.
CREATE TABLE seen_events (
  event_id   bigint PRIMARY KEY,
  created_at timestamptz NOT NULL,
  seen_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE daily_activity (
  day      date NOT NULL,
  currency text NOT NULL,
  kind     text NOT NULL,
  entries  bigint NOT NULL,
  amount   bigint NOT NULL,  -- minor units, debits only
  PRIMARY KEY (day, currency, kind)
);

GRANT USAGE ON SCHEMA reporting TO event_worker;
GRANT SELECT, INSERT ON seen_events TO event_worker;
GRANT SELECT, INSERT, UPDATE ON daily_activity TO event_worker;

RESET ROLE;
RESET search_path;
