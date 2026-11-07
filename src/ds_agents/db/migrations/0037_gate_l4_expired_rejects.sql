-- 0037_gate_l4_expired_rejects.sql (M3b review finding 4): a confirm_l4 gate that expired carries the decision `reject`, never `approve`.
-- 0001's CHECKs refuse status approved by timeout; this closes status expired with an approving decision (schedule.py reads that as approved).
ALTER TABLE core.gates ADD CONSTRAINT gates_confirm_l4_expired_rejects
    CHECK (kind <> 'confirm_l4' OR status <> 'expired' OR decision ->> 'action' = 'reject');
