# How it was built

Intellix was built by one person directing a team of AI coding agents (Claude Code sessions with role-specific agent
definitions). The interesting part is not that agents wrote code; it is the process that kept a large, stateful
system coherent across many sessions that each started with no memory of the last. Every step of that process left a
file in this repository.

## 1. A design debate, settled in writing

Before any code, two models argued the design from different angles: one from platform reliability, one from
data-science methodology and agent cognition. Each wrote an independent proposal, then critiqued the other's
([debate rounds](debate/round1-opus.md)). A moderator resolved what the second round left open into
[CONSENSUS.md](debate/CONSENSUS.md): twenty-two numbered decisions (D1–D22), the agent role catalog and the test
that would settle the one question argument could not.

The debate changed the starting assumptions. A LangGraph supervisor was rejected as the core, because supersteps are
barriers and an interrupt freezes unrelated branches. Thirteen department personas became seven agents with desks and
skill packs. Free-form method choice became decision tables plus pre-registration.

## 2. Open questions settled by measurement

What the debate could not settle went to a spike or a bake-off, and the result became an architecture decision record
in `docs/adr/`. The run substrate is the clearest case: DBOS Transact and a LangGraph kernel ran the same seven-step
plan against scripted crash and concurrency tests, neither met the selection rule, and the in-house reconciler was
built and passed them ([ADR-0001](adr/0001-run-substrate.md)). Other ADRs settled where artifacts live, how containers
reach host services and which language each component may use. A change to a consensus decision always needs an ADR.

## 3. Frozen contracts per milestone

The work was cut into milestones, M0 to M10 ([implementation plan](IMPLEMENTATION_PLAN.md)). Each began by freezing a
contract, `docs/contracts/M<n>.md`: the exact pydantic models, SQL, HTTP routes, event kinds and CLI commands the
milestone would introduce. Implementers matched them exactly. A needed change went back to the architect, and to an
ADR if it touched a consensus decision. Cross-process payloads also have JSON Schemas and golden fixtures in
`contracts/`, so any component could later be reimplemented in another language without changing its callers.

## 4. Work packages with disjoint file ownership

Each milestone was split into work packages, each owned by one agent with a disjoint set of files, so parallel agents
never edited the same file. The kind of package chose who built and who reviewed it:

| Kind | Built by | Reviewed by |
|---|---|---|
| backend | implementer | adversarial code reviewer |
| infra | implementer | security auditor |
| content (cookbooks, skill packs) | implementer | data-science methodologist |
| frontend | UI builder | adversarial code reviewer |
| tests | test engineer | adversarial code reviewer |

The agent definitions are in `.claude/agents/`, and the saved workflows that drive a milestone (`build-milestone`,
`review-milestone`, `cookbook-factory`, `adr-panel`) are in `.claude/workflows/`. Tests came first and are hermetic by
default: fake drivers, mocked HTTP transports, no network, no real model.

## 5. Green tests are not a working system

Every milestone ended with a live acceptance table run on the real stack. The decision log (`docs/notes/DECISIONS.md`,
kept in the repository but not on this site) records each live deploy, each failed run and its cause, and every
decision taken while the owner was away, with the alternatives, the evidence, how to reverse it and whether the owner
has reviewed it.

Those failures shaped the system. In the classifier demo alone, runs stopped on a masked checks line, guessed field
names, a padded pre-registration echo and a locked calibration rule; each became a fix in a cookbook, a skill pack or
the platform, and three read-only audits then found more text-versus-check slips before they could cost runs.

## 6. A checkpoint and a deliberate pause

Late in the build the plan was cut back on purpose. [ADR-0019](adr/0019-checkpoint-c1-portfolio-pause.md) stopped the
catalog breadth and most hardening, and defined checkpoint C1: finish the knowledge loops, prove five demo jobs live,
add backup and restore and a regression gate, then pause. C1 closed on 2026-12-04 (L-169). Further work is one
cookbook, skill or fix for one real problem, through [the runbook](runbooks/add-a-cookbook.md).

## The human role

The owner set the goals, accepted or rejected each ADR, made every decision that touched money, security exposure or
personal accounts, and ran the steps that needed hands on the PC. The agents did the rest, inside contracts they could
not change on their own.
