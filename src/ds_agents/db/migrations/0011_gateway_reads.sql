-- 0011_gateway_reads.sql (M2a): what the gateway reads and writes besides 0004's grants (docs/contracts/M2a.md §3.2, §7).

ALTER TABLE core.tg_messages
    ADD COLUMN gone_at timestamptz,                         -- the message no longer exists or can no longer be edited
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT now(),
    ADD CONSTRAINT tg_messages_progress_has_run CHECK (kind <> 'progress' OR run_id IS NOT NULL);
CREATE UNIQUE INDEX tg_messages_progress_run ON core.tg_messages (chat_id, run_id) WHERE kind = 'progress';
CREATE INDEX tg_messages_run ON core.tg_messages (run_id, kind) WHERE run_id IS NOT NULL;
CREATE INDEX tg_messages_gate ON core.tg_messages (gate_id) WHERE gate_id IS NOT NULL;

-- committed LLM spend per run: the gateway reads this, never core.ledger (M2a-D22)
CREATE VIEW core.run_spend AS
    SELECT run_id, sum(qty) AS usd FROM core.ledger WHERE kind = 'llm_usd' AND phase = 'commit' GROUP BY run_id;
GRANT SELECT ON core.run_spend TO dsa_gateway;

-- INSERT ... ON CONFLICT (dedupe_key) DO NOTHING infers its arbiter from the column, which needs SELECT on it
-- (measured on 17.11: refused without). Only that column: payloads stay unreadable to the gateway.
GRANT SELECT (dedupe_key) ON core.commands TO dsa_gateway;
