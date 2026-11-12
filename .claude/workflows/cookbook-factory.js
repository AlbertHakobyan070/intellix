export const meta = {
  name: 'cookbook-factory',
  description: 'Author DS cookbooks with their skill packs, decision tables, checks and golden tests; prove each golden passes; methodology review with a fix loop',
  whenToUse: 'M5 and M9 content work. args: {ids: [...]} or {area: "stats"}, plus optional contracts: [paths], brief: string (task-specific grants and duties), notes: string',
  phases: [
    { title: 'Select', detail: 'resolve which catalogue entries to build' },
    { title: 'Author', detail: 'cookbook YAML + skill pack + tables + checks + goldens' },
    { title: 'Prove', detail: 'compile, run goldens and trap datasets' },
    { title: 'Review', detail: 'methodologist tries to break it; bounded fixes' },
  ],
}

const MAX_FIX = (args && args.max_fix_rounds) || 2
const CONTRACTS = ((args && args.contracts) || []).join(', ')
const BRIEF = (args && args.brief) || ''
const SCR = 'A:/DS_Vault/caches/tmp/claude/3aade6d28422c42d/7cb11e27-c4ec-410d-9f36-a76c7fa02c14/scratchpad'
// Agents do not see the lead's brief: every prompt carries these rules (memory: restate-brief-rules-in-agent-prompts).
const RULES = `
Hard rules (the lead's brief; you do not see it otherwise):
${CONTRACTS ? `- The frozen contract (${CONTRACTS}) is the source of truth for what this cookbook must contain; where it is ambiguous or wrong, report a blocker with the section and your reading, and implement the most conservative reading.` : ''}
- Edit only cookbooks/**, skills/**, recipes/**, agents/charters/** and the files the task brief grants. Never edit src/** or tests/** unless granted; report anything else you need as a blocker.
- No git writes; no Docker, docker compose, wsl or network calls; never read or print .env or any secret; never search from a drive root.
- Run tests with TMPDIR, TEMP and TMP set to ${SCR}/tmp: \`uv run dsa cookbook test <id>\` (pure half; never --live), \`uv run pytest -q skills\` (needs VIRTUAL_ENV=.venv uv pip install -e ".[dev,checks]"), and the tests of any granted file. No full suite, no -n/xdist.
- Cite a source for every non-obvious statistical rule. Report what you ran and its real output; never claim a pass you did not see.
${(args && args.notes) || ''}`
const SELECT = {
  type: 'object',
  properties: {
    items: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          id: { type: 'string' },
          purpose: { type: 'string' },
          skills: { type: 'array', items: { type: 'string' } },
          tables: { type: 'array', items: { type: 'string' } },
          traps: { type: 'array', items: { type: 'string' } },
        },
        required: ['id', 'purpose'],
      },
    },
    skipped: { type: 'array', items: { type: 'string' } },
  },
  required: ['items', 'skipped'],
}
const BUILT = {
  type: 'object',
  properties: {
    files: { type: 'array', items: { type: 'string' } },
    goldens: { type: 'array', items: { type: 'string' } },
    notes: { type: 'string' },
  },
  required: ['files', 'goldens'],
}
const PROOF = {
  type: 'object',
  properties: {
    compiles: { type: 'boolean' },
    goldens_pass: { type: 'boolean' },
    traps_caught: { type: 'array', items: { type: 'string' } },
    traps_missed: { type: 'array', items: { type: 'string' } },
    errors: { type: 'array', items: { type: 'string' } },
  },
  required: ['compiles', 'goldens_pass', 'errors'],
}
const VERDICT = {
  type: 'object',
  properties: {
    verdict: { type: 'string', enum: ['ship', 'fix', 'reject'] },
    defects: { type: 'array', items: { type: 'object', properties: { problem: { type: 'string' }, failing_case: { type: 'string' }, fix: { type: 'string' } }, required: ['problem', 'fix'] } },
  },
  required: ['verdict', 'defects'],
}

phase('Select')
const sel = await agent(`From docs/COOKBOOKS.md (format and catalogue) pick the cookbooks to build now:
${args && args.ids ? 'exactly these ids: ' + args.ids.join(', ') : 'every catalogue entry of area "' + ((args && args.area) || 'all') + '" not yet present under cookbooks/'}.
For each give its purpose, the skill packs it needs, the decision tables it uses and the trap datasets that must
trip its checks. List anything skipped with the reason.${BRIEF ? '\nTask brief: ' + BRIEF : ''}${RULES}`, { agentType: 'dsa-architect', schema: SELECT, label: 'select' })
if (sel.skipped.length) log('Skipped: ' + sel.skipped.join('; '))
log(`Building ${sel.items.length} cookbooks`)

const results = await pipeline(
  sel.items,
  (item) => agent(`Author cookbook ${item.id} (${item.purpose}) exactly in the format of docs/COOKBOOKS.md:
one Markdown file cookbooks/<area>/<id>.md (YAML front matter = the compiled part; body = the procedure, pitfalls
and interpretation language); skill packs ${(item.skills || []).join(', ') || '(as needed)'} under skills/<pack>/
(SKILL.md + checks/*.py + templates/ + rubrics/ + tables/*.csv decision tables with first-match rows, a wildcard
default row and why_not/source columns, for ${(item.tables || []).join(', ') || 'any decision it makes'});
the owner-facing recipe recipes/<area>/<recipe id>.md per docs/RECIPE_BOOK.md §2 (template, slots mapped to the
cookbook params, an example_request that must classify to this cookbook); golden tests under
cookbooks/<area>/goldens/ with synthetic data whose ground truth is known, plus the trap cases
${(item.traps || []).join(', ') || 'relevant to it'}. Cite a source for every non-obvious rule in the skill body.${BRIEF ? '\nTask brief: ' + BRIEF : ''}${RULES}`,
    { agentType: 'dsa-implementer', schema: BUILT, phase: 'Author', label: `author ${item.id}` }),
  (built, item) => agent(`Prove cookbook ${item.id}: run \`uv run dsa cookbook test ${item.id}\` (the pure half: three compiles
give one digest, must_not on the plan, the table choice per golden) and \`uv run pytest -q skills\`, and report which goldens
and trap cases pass, which traps its checks caught or missed, and any error verbatim. Do not edit the cookbook.${RULES}`, { agentType: 'dsa-test-engineer', schema: PROOF, phase: 'Prove', label: `prove ${item.id}` })
    .then((proof) => ({ item, built, proof })),
  async (x) => {
    let review = await agent(`Try to break cookbook ${x.item.id}: its decision tables at the edges, its checks on
trap data, its pre-registration fields, its report template, and its conformance to the frozen contract.
Proof so far: ${JSON.stringify(x.proof)}.${BRIEF ? '\nTask brief: ' + BRIEF : ''}${RULES}`,
      { agentType: 'dsa-ds-methodologist', schema: VERDICT, phase: 'Review', label: `review ${x.item.id}` })
    let rounds = 0
    while (review && review.verdict === 'fix' && rounds < MAX_FIX) {
      rounds++
      await agent(`Fix cookbook ${x.item.id} for these defects, adding a golden case per defect:
${review.defects.map((d, i) => `${i + 1}. ${d.problem} (failing case: ${d.failing_case || 'n/a'}) -> ${d.fix}`).join('\n')}${RULES}`,
        { agentType: 'dsa-implementer', schema: BUILT, phase: 'Review', label: `fix ${x.item.id} #${rounds}` })
      review = await agent(`Re-review cookbook ${x.item.id} after fixes; run \`uv run dsa cookbook test ${x.item.id}\` first.${RULES}`,
        { agentType: 'dsa-ds-methodologist', schema: VERDICT, phase: 'Review', label: `re-review ${x.item.id} #${rounds}` })
    }
    return { id: x.item.id, verdict: review ? review.verdict : 'missing', rounds,
             goldens_pass: x.proof ? x.proof.goldens_pass : false, traps_missed: x.proof ? (x.proof.traps_missed || []) : [] }
  },
)

const done = results.filter(Boolean)
const notShipped = done.filter((r) => r.verdict !== 'ship')
if (notShipped.length) log('Not shipped: ' + notShipped.map((r) => `${r.id} (${r.verdict})`).join(', '))
return { built: done, not_shipped: notShipped.map((r) => r.id) }
