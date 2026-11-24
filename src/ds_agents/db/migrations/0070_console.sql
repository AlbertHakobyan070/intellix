-- 0070_console.sql (M7 W0g; docs/contracts/M7.md §12.1): session revocation and its mark, local sessions, /team's plan
-- reads, hiding, the console's commands. dsa_api gets no new right: it never revokes (§2.5); its table-wide SELECT reads
-- revoked_at and its table-wide INSERT writes local (0004_roles_grants.sql:28, :30).
ALTER TABLE core.sessions ADD COLUMN revoked_at timestamptz;                                      -- the logout mark (§2.4)
ALTER TABLE core.sessions ADD COLUMN local boolean NOT NULL DEFAULT false;                        -- §2.4 step 8, §3.5
GRANT SELECT (user_id, created_at, expires_at, revoked, revoked_at), UPDATE (revoked, revoked_at)
    ON core.sessions TO dsa_gateway;                                                              -- /logout (§2.5, §8.7)
GRANT SELECT ON core.plan_revisions TO dsa_gateway;                                               -- /team (§9.4)
ALTER TABLE core.gates ADD COLUMN hidden_at timestamptz;                                          -- M3b-D27, §11
ALTER TABLE core.questions ADD COLUMN hidden_at timestamptz;
ALTER TABLE core.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE core.commands ADD CONSTRAINT commands_kind_check
    CHECK (kind IN ('start_run', 'gate_decision', 'answer', 'cancel', 'continue', 'fork', 'retry_step', 'replan', 'ingest',
                    'set_engines', 'set_setting', 'set_project', 'send_artifact'));
