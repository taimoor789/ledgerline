DROP SCHEMA reporting CASCADE;
DROP TABLE ledger.outbox_events;
REVOKE USAGE ON SCHEMA ledger FROM event_worker;
