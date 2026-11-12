-- 0036_gate_owner_attempt.sql (M3b-D19): which attempt owns an in-step gate or question, so CancelAttempt can end them with it.
-- NULL for rows the scheduler or the plan lifecycle owns. Not part of an id (L-37). Also the questions.timeout_s setting (TRD Gates).
ALTER TABLE core.gates ADD COLUMN owner_attempt integer CHECK (owner_attempt IS NULL OR owner_attempt >= 1);
ALTER TABLE core.questions ADD COLUMN owner_attempt integer CHECK (owner_attempt IS NULL OR owner_attempt >= 1);
INSERT INTO core.settings (key, value, updated_by) VALUES ('questions.timeout_s', '14400'::jsonb, 'migration:0036')
ON CONFLICT (key) DO NOTHING;
