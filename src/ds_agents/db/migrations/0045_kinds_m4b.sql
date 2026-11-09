-- 0045_kinds_m4b.sql (M4b; ADR-0008 row 33). Must equal src/ds_agents/events/kinds.d/M4b.json.
INSERT INTO core.event_kinds (kind, since) VALUES ('sandbox.measurement_invalid', 'M4b'), ('sandbox.cpu_unattributed', 'M4b');
