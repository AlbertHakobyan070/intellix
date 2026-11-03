-- 0005_kinds_v1.sql (M1): event kinds v1, the ledger kinds of TRD "Budgets", and the account-level budget settings.
-- Must equal src/ds_agents/events/kinds.d/M1.json and src/ds_agents/budget/kinds.d/M1.json (a test compares them).

INSERT INTO core.event_kinds (kind, since) VALUES
    ('run.created', 'M1'), ('run.classified', 'M1'), ('run.planned', 'M1'),
    ('plan.revision_proposed', 'M1'), ('plan.revision_applied', 'M1'), ('plan.locked', 'M1'), ('plan.deviation', 'M1'),
    ('run.started', 'M1'), ('run.draining', 'M1'), ('run.paused', 'M1'), ('run.paused_quota', 'M1'), ('run.resumed', 'M1'),
    ('run.completed', 'M1'), ('run.failed', 'M1'), ('run.cancelled', 'M1'), ('run.forked', 'M1'), ('run.fenced', 'M1'),
    ('step.ready', 'M1'), ('step.queued', 'M1'), ('step.started', 'M1'), ('step.completed', 'M1'), ('step.failed', 'M1'),
    ('step.skipped', 'M1'), ('step.degraded', 'M1'), ('step.retry', 'M1'), ('step.cancelled', 'M1'), ('step.progress', 'M1'),
    ('llm.call', 'M1'), ('call.reissued_uncommitted', 'M1'),
    ('tool.call', 'M1'), ('tool.result', 'M1'),
    ('check.pass', 'M1'), ('check.warn', 'M1'), ('check.fail', 'M1'),
    ('critic.verdict', 'M1'),
    ('gate.opened', 'M1'), ('gate.decided', 'M1'), ('gate.expired', 'M1'),
    ('question.asked', 'M1'), ('question.answered', 'M1'), ('question.defaulted', 'M1'),
    ('knowledge.route_decided', 'M1'), ('knowledge.evidence_added', 'M1'), ('knowledge.conflict', 'M1'),
    ('knowledge.argus_progress', 'M1'),
    ('artifact.registered', 'M1'), ('artifact.published', 'M1'),
    ('budget.reserved', 'M1'), ('budget.warning_80', 'M1'), ('budget.exhausted', 'M1'),
    ('eta.updated', 'M1'),
    ('sandbox.kernel_started', 'M1'), ('sandbox.queued', 'M1'), ('sandbox.oom', 'M1'), ('sandbox.timeout', 'M1'),
    ('sandbox.reaped', 'M1'), ('sandbox.egress', 'M1'),
    ('security.injection_suspect', 'M1'),
    ('service.degraded', 'M1'), ('service.recovered', 'M1'),
    ('hook.fired', 'M1'), ('hook.paused', 'M1');

INSERT INTO core.ledger_kinds (kind, unit, since) VALUES
    ('llm_usd', 'usd', 'M1'), ('llm_calls', 'count', 'M1'), ('sandbox_seconds', 'cpu_s', 'M1'),
    ('web_searches', 'count', 'M1'), ('web_fetches', 'count', 'M1'), ('noetrix_queries', 'count', 'M1'),
    ('argus_runs', 'count', 'M1'), ('plan_repairs', 'count', 'M1'), ('tool_calls', 'count', 'M1'),
    ('egress_bytes', 'bytes', 'M1');

-- account-level caps (TRD "Budgets"; owner-editable via /budget from M2)
INSERT INTO core.settings (key, value, updated_by) VALUES
    ('budget.daily_usd', '10'::jsonb, 'migration:0005'),
    ('budget.monthly_usd', '100'::jsonb, 'migration:0005')
ON CONFLICT (key) DO NOTHING;
