export const meta = {
  name: 'adr-panel',
  description: 'Settle an open design question with independent proposals from different angles, a scoring panel, and a synthesized ADR',
  whenToUse: 'When a spike or a milestone raises a design question (e.g. DBOS vs in-house reconciler after the M0 spike). args: {question: "...", evidence: ["docs/notes/M0.md", "..."], number: "0007"}',
  phases: [
    { title: 'Propose', detail: 'three independent designs from different angles' },
    { title: 'Judge', detail: 'each design scored on the same criteria by three judges' },
    { title: 'Decide', detail: 'synthesis from the winner, grafting the best of the others' },
  ],
}

if (!args || !args.question) throw new Error('Pass args: {question, evidence: [paths], number: "0007"}')
const Q = args.question
const EVIDENCE = (args.evidence || []).join(', ') || 'docs/debate/CONSENSUS.md, docs/TRD.md'
const NUMBER = args.number || 'XXXX'

const ANGLES = [
  'risk-first: what fails at 3 a.m. on a sleeping Windows PC, and how this design survives it',
  'simplicity-first: the least code and fewest moving parts that meet every guarantee in CONSENSUS',
  'DS-quality-first: what makes the team produce more correct, more reproducible analyses',
]
const PROPOSAL = {
  type: 'object',
  properties: {
    title: { type: 'string' },
    design: { type: 'string' },
    guarantees_met: { type: 'array', items: { type: 'string' } },
    risks: { type: 'array', items: { type: 'string' } },
    cost_to_build: { type: 'string' },
  },
  required: ['title', 'design', 'guarantees_met', 'risks', 'cost_to_build'],
}
const SCORE = {
  type: 'object',
  properties: {
    scores: { type: 'object', properties: { correctness: { type: 'number' }, operability: { type: 'number' }, build_cost: { type: 'number' }, ds_quality: { type: 'number' } }, required: ['correctness', 'operability', 'build_cost', 'ds_quality'] },
    fatal_flaw: { type: 'string' },
  },
  required: ['scores'],
}

phase('Propose')
const proposals = (await parallel(ANGLES.map((angle, i) => () =>
  agent(`Design question: ${Q}
Evidence to read first: ${EVIDENCE}.
Propose a design from this angle: ${angle}. Verify every library or platform fact you rely on.`,
    { agentType: 'dsa-architect', schema: PROPOSAL, phase: 'Propose', label: `proposal ${i + 1}` })))).filter(Boolean)

phase('Judge')
const scored = await pipeline(proposals, (p, _item, i) =>
  parallel([0, 1, 2].map((j) => () =>
    agent(`Score this proposal for "${Q}" from 0-10 on correctness, operability, build_cost (10 = cheapest)
and ds_quality, and name a fatal flaw if one exists. Proposal: ${JSON.stringify(p)}`,
      { schema: SCORE, phase: 'Judge', label: `judge p${i + 1} #${j + 1}`, effort: 'high' })))
    .then((ss) => {
      const valid = ss.filter(Boolean)
      const total = valid.reduce((acc, s) => acc + s.scores.correctness * 2 + s.scores.operability + s.scores.build_cost + s.scores.ds_quality, 0) / Math.max(1, valid.length)
      return { p, total, flaws: valid.map((s) => s.fatal_flaw).filter(Boolean) }
    }))

phase('Decide')
const ranked = scored.filter(Boolean).sort((a, b) => b.total - a.total)
log('Ranking: ' + ranked.map((r) => `${r.p.title} (${r.total.toFixed(1)})`).join(' > '))
const adr = await agent(`Write docs/adr/${NUMBER}-<slug>.md deciding: ${Q}
Take the winning proposal as the base and graft the best ideas of the others; address every fatal flaw the judges
named. Sections: Status (Accepted), Context, Decision, Consequences, Alternatives considered (with scores), Follow-ups.
Update docs/TRD.md where the decision changes it. Ranked proposals: ${JSON.stringify(ranked)}`,
  { agentType: 'dsa-architect', label: 'write ADR' })

return { question: Q, ranking: ranked.map((r) => ({ title: r.p.title, score: r.total, flaws: r.flaws })), adr }
