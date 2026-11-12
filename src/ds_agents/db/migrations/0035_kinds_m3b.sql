-- 0035_kinds_m3b.sql (M3b): the event kinds M3b adds (docs/contracts/M3b.md §3). Must equal
-- src/ds_agents/events/kinds.d/M3b.json (M1's kinds test compares them).
INSERT INTO core.event_kinds (kind, since) VALUES
    ('gate.cancelled', 'M3b'), ('question.cancelled', 'M3b'), ('tool.refused', 'M3b'),
    ('step.continued', 'M3b'), ('step.quota_wait', 'M3b');
