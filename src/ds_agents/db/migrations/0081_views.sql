-- 0081_views.sql (M8-2; docs/contracts/M8.md §4.1). Plain views over core; no free text, payload, quote, deliverable
-- number or session column (M8-D19).

CREATE VIEW core.v_step_agents AS                         -- step -> agent, kind, cookbook of the run's current revision
SELECT pr.run_id, s ->> 'id' AS step_id, coalesce(s ->> 'agent', '-') AS agent, s ->> 'kind' AS step_kind,
       coalesce(s -> 'origin' ->> 'cookbook', 'adhoc') AS cookbook
  FROM core.runs r
  JOIN core.plan_revisions pr ON pr.run_id = r.id AND pr.revision = r.current_revision
 CROSS JOIN LATERAL jsonb_array_elements(pr.ir -> 'steps') AS s;

CREATE VIEW core.v_llm_calls AS                           -- one row per llm.call event (base of v_latency, Ops percentiles)
SELECT e.id AS event_id, e.run_id, e.step_id, e.ts, (e.ts AT TIME ZONE 'UTC')::date AS day,
       CASE WHEN r.project_id ~ '^bench(-|$)' THEN 'bench' ELSE 'production' END AS population,
       e.data ->> 'role' AS role, e.data ->> 'tier' AS tier, e.data ->> 'profile' AS profile, e.data ->> 'provider' AS provider,
       coalesce(nullif(e.data ->> 'served_model', ''), e.data ->> 'requested_model') AS model,
       coalesce(sa.agent, '-') AS agent, (e.data ->> 'ok')::boolean AS ok, (e.data ->> 'latency_ms')::bigint AS latency_ms,
       (e.data ->> 'prompt_tokens')::bigint AS prompt_tokens, (e.data ->> 'completion_tokens')::bigint AS completion_tokens,
       (e.data ->> 'reasoning_tokens')::bigint AS reasoning_tokens,
       (e.data ->> 'cache_read_tokens')::bigint AS cache_read_tokens,
       (e.data ->> 'cache_write_tokens')::bigint AS cache_write_tokens, (e.data ->> 'usd')::numeric AS usd,
       CASE WHEN e.data ->> 'retry_reason' ~ '^[a-z][a-z0-9_:.-]{0,63}$' THEN e.data ->> 'retry_reason' END AS retry_reason,
       e.data ? '$blob' AS offloaded                      -- an offloaded record shows nulls (M1 §8.2)
  FROM core.events e JOIN core.runs r ON r.id = e.run_id
  LEFT JOIN core.v_step_agents sa ON sa.run_id = e.run_id AND sa.step_id = e.step_id
 WHERE e.kind = 'llm.call';

CREATE VIEW core.v_latency AS                             -- TRD: p50/p95 by role, model, agent (daily)
SELECT day, role, model, agent, count(*) AS calls, count(*) FILTER (WHERE ok) AS ok_calls,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok) AS p95_ms
  FROM core.v_llm_calls WHERE NOT offloaded GROUP BY day, role, model, agent;

CREATE VIEW core.v_cost_daily AS                          -- committed spend of every kind of unit usd (the money of record)
SELECT (l.ts AT TIME ZONE 'UTC')::date AS day, l.kind,
       CASE WHEN r.project_id ~ '^bench(-|$)' THEN 'bench' ELSE 'production' END AS population, coalesce(l.provider, '-') AS provider,
       coalesce(l.model, '-') AS model, coalesce(l.role, '-') AS role, coalesce(sa.agent, '-') AS agent,
       sum(l.qty) AS usd, count(*) AS commits, bool_or(l.estimated) AS estimated
  FROM core.ledger l JOIN core.ledger_kinds k ON k.kind = l.kind AND k.unit = 'usd'
  JOIN core.runs r ON r.id = l.run_id
  LEFT JOIN core.v_step_agents sa ON sa.run_id = l.run_id AND sa.step_id = l.step_id
 WHERE l.phase = 'commit'
 GROUP BY 1, 2, 3, 4, 5, 6, 7;

CREATE VIEW core.v_cache_ratio AS                         -- ratio null when the provider reported no cache token that day
SELECT day, provider, model, sum(prompt_tokens) AS prompt_tokens, sum(cache_read_tokens) AS cache_read_tokens,
       sum(cache_write_tokens) AS cache_write_tokens,
       CASE WHEN sum(cache_read_tokens) + sum(cache_write_tokens) > 0
            THEN sum(cache_read_tokens)::float8 / nullif(sum(prompt_tokens) + sum(cache_read_tokens) + sum(cache_write_tokens), 0)
       END AS ratio
  FROM core.v_llm_calls WHERE NOT offloaded GROUP BY day, provider, model;

CREATE VIEW core.v_errors AS                              -- by class: attempt:<failure>, llm:<reason>, tool:<name>, refused:<code>
SELECT (a.finished_at AT TIME ZONE 'UTC')::date AS day, 'attempt:' || coalesce(substring(a.error ->> 'failure' FROM '^[a-z_]+$'), 'other') AS class,
       count(*) AS n
  FROM core.step_attempts a WHERE a.status = 'failed' GROUP BY 1, 2
UNION ALL
SELECT day, 'llm:' || coalesce(retry_reason, 'error'), count(*) FROM core.v_llm_calls WHERE ok IS FALSE GROUP BY 1, 2
UNION ALL
SELECT (e.ts AT TIME ZONE 'UTC')::date, CASE e.kind WHEN 'tool.result' THEN 'tool:' ELSE 'refused:' END
       || coalesce(substring(CASE e.kind WHEN 'tool.result' THEN e.data ->> 'tool' ELSE e.data ->> 'code' END
                             FROM '^[a-z][a-z0-9_.]{0,63}$'), 'other'), count(*)
  FROM core.events e
 WHERE (e.kind = 'tool.result' AND e.data ->> 'status' = 'error') OR e.kind = 'tool.refused' GROUP BY 1, 2;

CREATE VIEW core.v_degradations AS                        -- step:<degradation>, service:<service>:<reason>
SELECT (a.finished_at AT TIME ZONE 'UTC')::date AS day, 'step:' || coalesce(substring(a.degradation FROM '^[a-z][a-z0-9_]*$'), 'other') AS name,
       count(*) AS n, count(DISTINCT a.run_id) AS runs
  FROM core.step_attempts a WHERE a.status = 'degraded' GROUP BY 1, 2
UNION ALL
SELECT (e.ts AT TIME ZONE 'UTC')::date, 'service:' || coalesce(substring(e.data ->> 'service' FROM '^[a-z][a-z0-9_]*$'), 'other')
       || ':' || coalesce(substring(e.data ->> 'reason' FROM '^[a-z][a-z0-9_:.-]{0,63}$'), 'other'), count(*), count(DISTINCT e.run_id)
  FROM core.events e WHERE e.kind = 'service.degraded' GROUP BY 1, 2;

CREATE VIEW core.v_checks AS
SELECT (e.ts AT TIME ZONE 'UTC')::date AS day,
       coalesce(substring(e.data ->> 'check_id' FROM '^[a-z][a-z0-9_]*\.[a-z0-9_]+$'), 'other') AS check_id,
       count(*) FILTER (WHERE e.kind = 'check.pass') AS passed, count(*) FILTER (WHERE e.kind = 'check.warn') AS warned,
       count(*) FILTER (WHERE e.kind = 'check.fail') AS failed
  FROM core.events e WHERE e.kind IN ('check.pass', 'check.warn', 'check.fail') GROUP BY 1, 2;

CREATE VIEW core.v_gate_waits AS                          -- one row per gate (base of v_gates and Ops' wait percentiles)
SELECT g.id AS gate_id, g.run_id, g.kind AS gate_kind, g.created_at, g.decided_at, g.status,
       CASE WHEN g.decided_by LIKE 'owner:%' THEN 'owner' WHEN g.decided_by LIKE 'auto:%' THEN 'auto'
            WHEN g.decided_by = 'timeout' THEN 'timeout' END AS decided_class,
       extract(epoch FROM g.decided_at - g.created_at)::float8 AS wait_s
  FROM core.gates g;

CREATE VIEW core.v_gates AS
SELECT (created_at AT TIME ZONE 'UTC')::date AS day, gate_kind, count(*) AS opened,
       count(*) FILTER (WHERE decided_class = 'owner') AS by_owner, count(*) FILTER (WHERE decided_class = 'auto') AS automatic,
       count(*) FILTER (WHERE decided_class = 'timeout') AS timed_out, count(*) FILTER (WHERE status = 'rejected') AS rejected,
       count(*) FILTER (WHERE status = 'open') AS open_now, count(DISTINCT run_id) AS runs
  FROM core.v_gate_waits GROUP BY 1, 2;

CREATE VIEW core.v_eta_coverage AS                        -- EVALUATION §10 per family, basis and population
SELECT family, basis, population, count(*) AS n,
       avg((actual_s <= p50_s)::int) AS coverage_50, avg((actual_s <= p80_s)::int) AS coverage_80,
       avg(abs(ln(greatest(actual_s, 1)) - ln(greatest(p50_s, 1)))) AS log_error,
       avg(ln(greatest(p80_s, 1) / greatest(p50_s, 1))) AS sharpness,
       ARRAY[count(*) FILTER (WHERE least(floor(pit * 10), 9) = 0), count(*) FILTER (WHERE least(floor(pit * 10), 9) = 1),
             count(*) FILTER (WHERE least(floor(pit * 10), 9) = 2), count(*) FILTER (WHERE least(floor(pit * 10), 9) = 3),
             count(*) FILTER (WHERE least(floor(pit * 10), 9) = 4), count(*) FILTER (WHERE least(floor(pit * 10), 9) = 5),
             count(*) FILTER (WHERE least(floor(pit * 10), 9) = 6), count(*) FILTER (WHERE least(floor(pit * 10), 9) = 7),
             count(*) FILTER (WHERE least(floor(pit * 10), 9) = 8), count(*) FILTER (WHERE least(floor(pit * 10), 9) = 9)]
           AS pit_hist                                -- ten bins; pit = 1 falls in the last
  FROM core.eta_predictions WHERE outcome = 'observed' GROUP BY 1, 2, 3;

CREATE VIEW core.v_eta_recent AS                          -- the ETA gate: the latest 200 observed production predictions
SELECT count(*) AS n, avg((actual_s <= p80_s)::int) AS coverage_80, avg((actual_s <= p50_s)::int) AS coverage_50
  FROM (SELECT actual_s, p50_s, p80_s FROM core.eta_predictions
         WHERE outcome = 'observed' AND population = 'production' ORDER BY settled_at DESC LIMIT 200) t;

CREATE VIEW core.v_eta_runs AS                            -- run level, first estimates: the M8 ADR's evidence (M8-D13)
SELECT population, count(*) AS n,
       avg((actual_s <= first_mc_p80_s)::int) AS mc_coverage_80, avg((actual_s <= first_cp_p80_s)::int) AS cp_coverage_80,
       avg(ln(greatest(first_mc_p80_s, 1) / greatest(first_mc_p50_s, 1))) AS mc_sharpness,
       avg(ln(greatest(first_cp_p80_s, 1) / greatest(first_cp_p50_s, 1))) AS cp_sharpness
  FROM core.eta_runs WHERE run_outcome = 'observed' GROUP BY 1;

CREATE VIEW core.v_sandbox AS                             -- ADR-0008 §1.3's measurements; never the _between columns
SELECT (measured_at AT TIME ZONE 'UTC')::date AS day, profile, status, count(*) AS executions,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY queued_ms) AS p50_queued_ms,
       count(*) FILTER (WHERE oom_killed) AS oom_kills, count(*) FILTER (WHERE cpu_contended) AS cpu_contended,
       sum(cpu_s) AS cpu_s, max(mem_peak) AS mem_peak_max
  FROM core.sandbox_executions GROUP BY 1, 2, 3;

CREATE VIEW core.v_knowledge_calls AS                     -- Noetrix, light web, ARGUS latency from the journal
SELECT (j.started_at AT TIME ZONE 'UTC')::date AS day, j.name AS tool, count(*) AS calls,
       count(*) FILTER (WHERE j.status = 'error') AS errors,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM j.finished_at - j.started_at) * 1000) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM j.finished_at - j.started_at) * 1000) AS p95_ms
  FROM core.journal j
 WHERE j.name ~ '^(noetrix|web|argus)\.[a-z0-9_.]+$' AND j.finished_at IS NOT NULL GROUP BY 1, 2;

CREATE VIEW core.v_knowledge_coverage AS                  -- abstention: coverage of M6's bundles by route (M6 §9.1)
SELECT (e.ts AT TIME ZONE 'UTC')::date AS day, coalesce(substring(e.data ->> 'route' FROM '^[a-z_]+$'), 'other') AS route,
       count(*) FILTER (WHERE e.data ->> 'coverage' = 'covered') AS covered,
       count(*) FILTER (WHERE e.data ->> 'coverage' = 'partial') AS partial,
       count(*) FILTER (WHERE e.data ->> 'coverage' = 'gap') AS gap
  FROM core.events e WHERE e.kind = 'knowledge.evidence_added' GROUP BY 1, 2;

CREATE VIEW core.v_ds_signals AS                          -- DS quality signals that events carry (TRD.md:1372)
SELECT (e.ts AT TIME ZONE 'UTC')::date AS day,
       CASE WHEN e.data ->> 'check_id' LIKE 'leak.%' THEN 'leakage_flagged'
            WHEN e.data ->> 'check_id' = 'stat.srm' AND e.kind = 'check.fail' THEN 'srm_failed'
            WHEN e.data ->> 'check_id' = 'stat.srm' THEN 'srm_checked'
            WHEN e.data ->> 'check_id' = 'stat.multiplicity_applied' AND e.kind = 'check.pass' THEN 'multiplicity_applied' END AS signal,
       count(*) AS n
  FROM core.events e
 WHERE (e.kind IN ('check.fail', 'check.warn') AND e.data ->> 'check_id' LIKE 'leak.%')
    OR (e.kind IN ('check.pass', 'check.warn', 'check.fail') AND e.data ->> 'check_id' = 'stat.srm')
    OR (e.kind = 'check.pass' AND e.data ->> 'check_id' = 'stat.multiplicity_applied')
 GROUP BY 1, 2
UNION ALL
SELECT (e.ts AT TIME ZONE 'UTC')::date, 'leakage_resolved', count(*)              -- a leak.* fail later passed in the same run
  FROM core.events e
 WHERE e.kind = 'check.pass' AND e.data ->> 'check_id' LIKE 'leak.%'
   AND EXISTS (SELECT 1 FROM core.events f WHERE f.run_id = e.run_id AND f.seq < e.seq AND f.kind = 'check.fail'
                AND f.data ->> 'check_id' = e.data ->> 'check_id')
 GROUP BY 1
UNION ALL
SELECT (e.ts AT TIME ZONE 'UTC')::date, 'numbers_cut', sum(jsonb_array_length(coalesce(e.data -> 'cut_numbers', '[]')))
  FROM core.events e WHERE e.kind = 'critic.verdict' AND e.data ->> 'stage' = 'grounding' GROUP BY 1;

GRANT SELECT ON core.v_step_agents, core.v_llm_calls, core.v_latency, core.v_cost_daily, core.v_cache_ratio, core.v_errors,
    core.v_degradations, core.v_checks, core.v_gate_waits, core.v_gates, core.v_eta_coverage, core.v_eta_recent,
    core.v_eta_runs, core.v_sandbox, core.v_knowledge_calls, core.v_knowledge_coverage, core.v_ds_signals
    TO dsa_api, dsa_orchestrator;
