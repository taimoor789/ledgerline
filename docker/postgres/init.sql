-- Dev only: the API logs in as ledger_api, a member of ledger_writer.
CREATE ROLE ledger_owner NOLOGIN;
CREATE ROLE ledger_writer NOLOGIN;
CREATE ROLE ledger_api LOGIN PASSWORD 'ledger_api' IN ROLE ledger_writer;
-- The agent logs in as ledger_agent, which can only read the agent views.
CREATE ROLE agent_reader NOLOGIN;
CREATE ROLE ledger_agent LOGIN PASSWORD 'ledger_agent' IN ROLE agent_reader;
-- The event relay and reporter.
CREATE ROLE event_worker NOLOGIN;
CREATE ROLE ledger_events LOGIN PASSWORD 'ledger_events' IN ROLE event_worker;
