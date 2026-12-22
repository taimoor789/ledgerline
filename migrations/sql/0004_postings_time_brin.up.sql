SET LOCAL ROLE ledger_owner;

-- Sub-day time windows. Postings arrive roughly in time order, so BRIN gets most of a
-- B-tree's benefit at a fraction of its size.
CREATE INDEX postings_time ON ledger.postings USING brin (effective_at);

RESET ROLE;
