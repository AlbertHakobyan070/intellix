-- 0090_m6_commands.sql (M6 W0k-b2e, numbered after 0070 so a fresh migrate keeps the M6 kinds (L-164); docs/contracts/M6.md M6-D2, M6-D34, M6-D40, §19.3): the M6 command kinds. The CHECK lists
-- every kind of engine/commands.py's KINDS (M7.md §12.1's rule): 0070's kinds plus resolve_conflict and pin_memory.
ALTER TABLE core.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE core.commands ADD CONSTRAINT commands_kind_check
    CHECK (kind IN ('start_run', 'gate_decision', 'answer', 'cancel', 'continue', 'fork', 'retry_step', 'replan', 'ingest',
                    'set_engines', 'set_setting', 'set_project', 'send_artifact', 'resolve_conflict', 'pin_memory'));
