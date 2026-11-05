-- 0015_kinds_m2b.sql (M2b): the event kinds M2b adds (docs/contracts/M2b.md §4). Must equal
-- src/ds_agents/events/kinds.d/M2b.json (M1's kinds test compares them).
INSERT INTO core.event_kinds (kind, since) VALUES ('run.claimed', 'M2b'), ('step.slot_acquired', 'M2b');
