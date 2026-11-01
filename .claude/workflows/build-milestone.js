export const meta = {
  name: 'build-milestone',
  description: 'Build one DS Agents milestone: freeze contracts, implement work packages in dependency waves, adversarially review and fix, verify the whole suite, write the milestone note',
  whenToUse: 'In a Claude Code session on the DS Agents repo (ultracode on). args: {milestone: "M3", max_fix_rounds: 2}. Reads docs/IMPLEMENTATION_PLAN.md, docs/TRD.md, docs/debate/CONSENSUS.md.',
  phases: [
    { title: 'Scope', detail: 'contracts frozen, work packages with disjoint file ownership' },
    { title: 'Implement', detail: 'one implementer per work package, dependency waves' },
    { title: 'Review', detail: 'adversarial review per work package, bounded fix loop' },
    { title: 'Verify', detail: 'full hermetic suite, lint, live acceptance checks' },
    { title: 'Close', detail: 'docs sync, milestone note, local commit' },
  ],
}

const M = args && args.milestone
if (!M) throw new Error('Pass args: {milestone: "M3"} (see docs/IMPLEMENTATION_PLAN.md)')
const MAX_FIX = (args && args.max_fix_rounds) || 2

const WP = {
  type: 'object',
  properties: {
    id: { type: 'string' },
    title: { type: 'string' },
    kind: { type: 'string', enum: ['backend', 'infra', 'frontend', 'content', 'tests'] },
    spec: { type: 'string' },
    owned_files: { type: 'array', items: { type: 'string' } },
    tests: { type: 'array', items: { type: 'string' } },
    acceptance: { type: 'array', items: { type: 'string' } },
    depends_on: { type: 'array', items: { type: 'string' } },
  },
  required: ['id', 'title', 'kind', 'spec', 'owned_files', 'acceptance', 'depends_on'],
}
const SCOPE = {
  type: 'object',
  properties: {
    milestone: { type: 'string' },
    goal: { type: 'string' },
    contracts_file: { type: 'string' },
    work_packages: { type: 'array', items: WP },
    live_checks: { type: 'array', items: { type: 'string' } },
  },
  required: ['milestone', 'goal', 'contracts_file', 'work_packages', 'live_checks'],
}
const IMPL = {
  type: 'object',
  properties: {
    files_changed: { type: 'array', items: { type: 'string' } },
    tests_added: { type: 'array', items: { type: 'string' } },
    commands_run: { type: 'array', items: { type: 'string' } },
    tests_pass: { type: 'boolean' },
    blockers: { type: 'array', items: { type: 'string' } },
    notes: { type: 'string' },
  },
  required: ['files_changed', 'tests_pass', 'blockers'],
}
const REVIEW = {
  type: 'object',
  properties: {
    verdict: { type: 'string', enum: ['pass', 'fix'] },
    findings: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          severity: { type: 'string', enum: ['critical', 'major', 'minor'] },
          file: { type: 'string' },
          problem: { type: 'string' },
          evidence: { type: 'string' },
          fix: { type: 'string' },
        },
        required: ['severity', 'problem', 'fix'],
      },
    },
  },
  required: ['verdict', 'findings'],
}
const VERIFY = {
  type: 'object',
  properties: {
    pass: { type: 'boolean' },
    failures: {
      type: 'array',
      items: {
        type: 'object',
        properties: { test: { type: 'string' }, file: { type: 'string' }, error: { type: 'string' } },
        required: ['error'],
      },
    },
    live_checks: {
      type: 'array',
      items: {
        type: 'object',
        properties: { check: { type: 'string' }, result: { type: 'string' }, pass: { type: 'boolean' } },
        required: ['check', 'pass'],
      },
    },
  },
  required: ['pass', 'failures', 'live_checks'],
}

const IMPLEMENTER = { backend: 'dsa-implementer', infra: 'dsa-implementer', content: 'dsa-implementer',
                      frontend: 'dsa-ui-builder', tests: 'dsa-test-engineer' }
const REVIEWER = { backend: 'dsa-reviewer', infra: 'dsa-security-auditor', content: 'dsa-ds-methodologist',
                   frontend: 'dsa-reviewer', tests: 'dsa-reviewer' }

// Does owned path `a` include path `b`? Exact match, "dir/**" (everything under dir/) or a trailing "*" prefix.
function covers(a, b) {
  if (a === b) return true
  if (a.endsWith('/**')) return b.startsWith(a.slice(0, -2))
  if (a.endsWith('*')) return b.startsWith(a.slice(0, -1))
  return false
}

function clashes(wps) {
  const all = wps.flatMap((wp) => wp.owned_files.map((f) => ({ f, id: wp.id })))
  const out = []
  for (let i = 0; i < all.length; i++) {
    for (let j = i + 1; j < all.length; j++) {
      const a = all[i]
      const b = all[j]
      if (a.id !== b.id && (covers(a.f, b.f) || covers(b.f, a.f))) out.push(`${a.f} (${a.id}) overlaps ${b.f} (${b.id})`)
    }
  }
  return out
}

function waves(wps) {
  const ids = new Set(wps.map((w) => w.id))
  const done = new Set()
  let left = wps.slice()
  const out = []
  while (left.length) {
    const ready = left.filter((w) => w.depends_on.every((d) => done.has(d) || !ids.has(d)))
    if (!ready.length) throw new Error('dependency cycle among: ' + left.map((w) => w.id).join(', '))
    out.push(ready)
    ready.forEach((w) => done.add(w.id))
    left = left.filter((w) => !done.has(w.id))
  }
  return out
}

const implPrompt = (wp) => `Implement work package ${wp.id} of milestone ${M}: "${wp.title}".
Spec:
${wp.spec}
You own ONLY these files (create them if missing): ${wp.owned_files.join(', ')}.
Tests to add: ${(wp.tests || []).join(', ') || 'as the spec requires'}.
Acceptance: ${wp.acceptance.join(' | ')}.
Frozen contracts: docs/contracts/${M}.md (match them exactly). Other work packages are editing other
files at the same time: run only your own tests (pytest <your test files>), never the whole suite,
and never touch a file you do not own (report it as a blocker instead).`

const reviewPrompt = (wp, impl) => `Review work package ${wp.id} of milestone ${M} ("${wp.title}").
Files changed: ${(impl && impl.files_changed || []).join(', ')}. Acceptance: ${wp.acceptance.join(' | ')}.
Check it against docs/contracts/${M}.md, docs/TRD.md and docs/debate/CONSENSUS.md. Report only findings
you substantiated (a failing test, a concrete input, or a precise contract mismatch). verdict "fix" only
for critical or major findings.`

const fixPrompt = (wp, review) => `Fix work package ${wp.id} of milestone ${M} for these review findings:
${review.findings.map((f, i) => `${i + 1}. [${f.severity}] ${f.file || ''} ${f.problem} -> ${f.fix}`).join('\n')}
Stay inside your owned files: ${wp.owned_files.join(', ')}. Add a regression test per finding.`

phase('Scope')
let scope = await agent(
  `Plan milestone ${M} of docs/IMPLEMENTATION_PLAN.md. First write or refresh the frozen contracts file
docs/contracts/${M}.md (pydantic models, SQL DDL, HTTP routes, event kinds, CLI commands this milestone
introduces or changes). Then split the milestone into work packages that each own a DISJOINT set of
files, with tests, acceptance checks and dependencies. Include the milestone's live acceptance checks.
Prefer 3-8 work packages; content work (cookbooks, skill packs) is kind "content".`,
  { agentType: 'dsa-architect', schema: SCOPE, label: `scope ${M}` })
if (!scope) throw new Error('scoping failed')

let bad = clashes(scope.work_packages)
if (bad.length) {
  log(`Ownership clashes: ${bad.join('; ')} - asking the architect to re-split`)
  scope = await agent(
    `Your plan for ${M} gives the same file to two work packages: ${bad.join('; ')}. Re-split so every
file has exactly one owner (merge or reorder packages) and return the full corrected plan.`,
    { agentType: 'dsa-architect', schema: SCOPE, label: `re-scope ${M}` })
  bad = clashes(scope.work_packages)
  if (bad.length) throw new Error('ownership still overlaps: ' + bad.join('; '))
}
const plan = waves(scope.work_packages)
log(`${M}: ${scope.work_packages.length} work packages in ${plan.length} waves - ${scope.goal}`)

const built = []
for (let i = 0; i < plan.length; i++) {
  const wave = plan[i]
  log(`Wave ${i + 1}/${plan.length}: ${wave.map((w) => w.id).join(', ')}`)
  const out = await pipeline(
    wave,
    (wp) => agent(implPrompt(wp), { agentType: IMPLEMENTER[wp.kind] || 'dsa-implementer', schema: IMPL,
                                     phase: 'Implement', label: `impl ${wp.id}` }),
    async (impl, wp) => {
      if (!impl) return { wp, impl: null, review: null, rounds: 0 }
      let review = await agent(reviewPrompt(wp, impl), { agentType: REVIEWER[wp.kind] || 'dsa-reviewer',
                                                         schema: REVIEW, phase: 'Review', label: `review ${wp.id}` })
      let rounds = 0
      let last = impl
      while (review && review.verdict === 'fix' && rounds < MAX_FIX) {
        rounds++
        last = await agent(fixPrompt(wp, review), { agentType: IMPLEMENTER[wp.kind] || 'dsa-implementer',
                                                     schema: IMPL, phase: 'Review', label: `fix ${wp.id} #${rounds}` })
        review = await agent(reviewPrompt(wp, last || impl), { agentType: REVIEWER[wp.kind] || 'dsa-reviewer',
                                                               schema: REVIEW, phase: 'Review',
                                                               label: `re-review ${wp.id} #${rounds}` })
      }
      return { wp, impl: last, review, rounds }
    },
  )
  built.push(...out.filter(Boolean))
  const blocked = out.filter((r) => r && r.impl && r.impl.blockers && r.impl.blockers.length)
  if (blocked.length) log(`Blockers in wave ${i + 1}: ` + blocked.map((r) => `${r.wp.id}: ${r.impl.blockers.join(' / ')}`).join('; '))
}

const unresolved = built.filter((r) => !r.review || r.review.verdict !== 'pass')
if (unresolved.length) log(`Still failing review after ${MAX_FIX} rounds: ${unresolved.map((r) => r.wp.id).join(', ')}`)

phase('Verify')
const verifyPrompt = `Milestone ${M} is implemented. Without changing any code: run the whole hermetic suite
(uv run pytest -q), uv run ruff check, and these live acceptance checks: ${scope.live_checks.join(' | ')}.
Report every failure with the test id, the file it points at and the error, and the live acceptance table.`
let verify = await agent(verifyPrompt, { agentType: 'dsa-test-engineer', schema: VERIFY, label: 'verify' })
let fixRound = 0
while (verify && !verify.pass && fixRound < MAX_FIX) {
  fixRound++
  const byWp = {}
  for (const f of verify.failures) {
    const owner = scope.work_packages.find((wp) => f.file && wp.owned_files.some((o) => f.file.includes(o) || o.includes(f.file)))
    const key = owner ? owner.id : 'unowned'
    ;(byWp[key] = byWp[key] || []).push(f)
  }
  log(`Verify round ${fixRound}: ${verify.failures.length} failures across ${Object.keys(byWp).length} owners`)
  await parallel(Object.entries(byWp).map(([id, fails]) => () => {
    const wp = scope.work_packages.find((w) => w.id === id)
    const files = wp ? wp.owned_files.join(', ') : 'the files the failures point at (no single owner: keep the change minimal)'
    return agent(`Fix these failures from the full-suite run of ${M}:
${fails.map((f) => `- ${f.test || ''} ${f.file || ''}: ${f.error}`).join('\n')}
You may edit: ${files}. Run the failing tests until they pass.`,
      { agentType: wp ? (IMPLEMENTER[wp.kind] || 'dsa-implementer') : 'dsa-implementer', schema: IMPL,
        phase: 'Verify', label: `fix-suite ${id} #${fixRound}` })
  }))
  verify = await agent(verifyPrompt, { agentType: 'dsa-test-engineer', schema: VERIFY, label: `re-verify #${fixRound}` })
}

phase('Close')
const note = await agent(`Close milestone ${M}. Sync docs/TRD.md and docs/contracts/${M}.md with what the code
now does (list any deviation from docs/debate/CONSENSUS.md instead of changing the decision), and write
docs/notes/${M}.md: what was built per work package, decisions taken, verified facts, open issues, and this
live acceptance table: ${JSON.stringify(verify ? verify.live_checks : [])}. Then stage everything and make ONE
local commit "${M}: <one-line summary>" with a body listing the work packages. Do not push.
Return the commit hash and a five-line summary.`, { agentType: 'dsa-docs-keeper', label: `close ${M}` })

return {
  milestone: M,
  goal: scope.goal,
  work_packages: built.map((r) => ({ id: r.wp.id, review: r.review ? r.review.verdict : 'missing', fix_rounds: r.rounds })),
  unresolved_reviews: unresolved.map((r) => r.wp.id),
  suite_pass: verify ? verify.pass : false,
  live_checks: verify ? verify.live_checks : [],
  close: note,
}
