export const meta = {
  name: 'review-milestone',
  description: 'Exhaustive adversarial review of a DS Agents milestone diff: diverse finders until dry, three-lens verification, a ranked report',
  whenToUse: 'After build-milestone, before merging. args: {milestone: "M3", base: "main"}',
  phases: [
    { title: 'Find', detail: 'one finder per dimension, repeated until two rounds find nothing new' },
    { title: 'Verify', detail: 'each new finding judged by three lenses; kept on 2 of 3' },
    { title: 'Report', detail: 'ranked findings written to docs/reviews/' },
  ],
}

const M = (args && args.milestone) || 'current'
const BASE = (args && args.base) || 'main'
const MAX_ROUNDS = (args && args.max_rounds) || 4

const DIMENSIONS = [
  { key: 'contracts', agentType: 'dsa-reviewer', prompt: 'contract drift: code vs docs/contracts/*.md (names, fields, types, routes, event kinds, SQL)' },
  { key: 'engine', agentType: 'dsa-reviewer', prompt: 'run-engine correctness: deterministic compile/validate/schedule, gates blocking only their branch, lease or workflow recovery, idempotency keys, outbox at-most-once, replay divergence, budget reservation' },
  { key: 'security', agentType: 'dsa-security-auditor', prompt: 'security: sandbox isolation (network, mounts, Docker socket, capabilities, root), secrets in code/logs/prompts, initData/session auth, CSP, tunnel exposure, prompt-injection paths to side effects, data-policy bypass' },
  { key: 'methodology', agentType: 'dsa-ds-methodologist', prompt: 'DS methodology in cookbooks, decision tables, checks and report templates: test choice, leakage, CV design, multiplicity, effect sizes and CIs, calibration, backtests, causal identification, pre-registration enforcement' },
  { key: 'tests', agentType: 'dsa-test-engineer', prompt: 'test quality: missing failure cases, tests that cannot fail, hermeticity breaks, flaky timing, missing crash/sleep/lease-loss coverage' },
  { key: 'ux', agentType: 'dsa-ui-builder', prompt: 'Mini App and Telegram UX vs docs/CONSOLE_UX_BRIEF.md and docs/MINIAPP_APP_FLOW.md: missing states, MainButton misuse, CSP violations, chart rules, accessibility, text over 4096 chars in chat' },
]

const FINDINGS = {
  type: 'object',
  properties: {
    findings: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          title: { type: 'string' },
          file: { type: 'string' },
          line: { type: 'number' },
          severity: { type: 'string', enum: ['critical', 'major', 'minor'] },
          scenario: { type: 'string' },
          fix: { type: 'string' },
        },
        required: ['title', 'file', 'severity', 'scenario'],
      },
    },
  },
  required: ['findings'],
}
const VERDICT = {
  type: 'object',
  properties: { real: { type: 'boolean' }, reason: { type: 'string' } },
  required: ['real', 'reason'],
}
const key = (f) => `${f.file}:${f.line || 0}:${f.title.toLowerCase().slice(0, 60)}`

const seen = new Set()
const confirmed = []
let dry = 0
let round = 0
while (dry < 2 && round < MAX_ROUNDS) {
  round++
  phase('Find')
  const found = (await parallel(DIMENSIONS.map((d) => () =>
    agent(`Review the diff \`git diff ${BASE}...HEAD\` of milestone ${M} for ${d.prompt}.
Already reported (do not repeat): ${[...seen].slice(0, 200).join(' | ') || 'nothing yet'}.
Report only issues you can point at precisely, with a concrete failure scenario.`,
      { agentType: d.agentType, schema: FINDINGS, phase: 'Find', label: `find ${d.key} r${round}` }))))
    .filter(Boolean).flatMap((r) => r.findings)
  const fresh = found.filter((f) => !seen.has(key(f)))
  if (!fresh.length) { dry++; log(`Round ${round}: nothing new (${dry}/2 dry)`); continue }
  dry = 0
  fresh.forEach((f) => seen.add(key(f)))
  log(`Round ${round}: ${fresh.length} new findings to verify`)
  phase('Verify')
  const judged = await parallel(fresh.map((f) => () =>
    parallel(['does it reproduce (write or describe the failing test)', 'is it a real defect against the contracts and CONSENSUS, not a style preference', 'would the proposed fix be correct and safe'].map((lens) => () =>
      agent(`Judge this review finding through one lens: ${lens}.
Finding: [${f.severity}] ${f.title} at ${f.file}:${f.line || '?'}
Scenario: ${f.scenario}
Proposed fix: ${f.fix || '(none)'}
Default to real=false when you cannot substantiate it.`, { schema: VERDICT, phase: 'Verify', label: `verify ${f.file}`, effort: 'high' })))
      .then((vs) => ({ f, votes: vs.filter(Boolean), real: vs.filter(Boolean).filter((v) => v.real).length >= 2 }))))
  confirmed.push(...judged.filter((j) => j.real).map((j) => j.f))
}
if (round >= MAX_ROUNDS && dry < 2) log(`Stopped after ${MAX_ROUNDS} rounds while findings were still appearing; run again for more coverage`)

phase('Report')
const order = { critical: 0, major: 1, minor: 2 }
confirmed.sort((a, b) => order[a.severity] - order[b.severity])
await agent(`Write docs/reviews/${M}-review.md: a ranked table of these verified findings (severity, file:line,
title, failure scenario, fix) and a short verdict (ship / fix first). Findings JSON:
${JSON.stringify(confirmed)}`, { agentType: 'dsa-docs-keeper', label: 'report' })

return { milestone: M, rounds: round, verified: confirmed.length, findings: confirmed }
