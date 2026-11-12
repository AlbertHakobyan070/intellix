"""Engine role ids, their tiers and failure-policy classes — a contract,
no behaviour (ported from ARGUS ``engines/roles.py``; the DS catalogue is the
one settled in docs/debate/CONSENSUS.md §3).

Every LLM call names one of these roles; ``ds_agents_engines.json`` binds each
role to a provider/model through a profile. Unknown role anywhere →
``ValueError`` (never silent); ``schema.py`` validates role ids and
``on_exhausted`` policies against these tables.

Tiers:
- ``cheap``    — routing, extraction, digests, titles, summaries (Haiku 5.5 / a free proxy).
- ``strong``   — specialist reasoning, code, schema design, synthesis, report prose (Sonnet 5.5).
- ``frontier`` — plan drafting for workflows and projects (Opus 5.5; Fable 5.1 opt-in).
- ``judge``    — critique, grounding and benchmark judging; ideally another model family
                 than the writers (``registry.summarize_calls`` warns when it is not).
"""
from __future__ import annotations

from typing import Literal

Tier = Literal["cheap", "strong", "frontier", "judge"]

ROLES: tuple[str, ...] = (
    # intake agent
    "intake.classify", "intake.clarify", "chat.answer",
    # planner agent
    "plan.draft", "plan.repair", "method.select",
    # critic agent (plan, results and grounding passes)
    "plan.review", "review.critique", "review.grounding",
    # researcher agent
    "knowledge.route", "knowledge.digest", "knowledge.synthesize",
    # analyst and data_engineer agents
    "specialist.reason", "design.schema", "code.write", "code.repair",
    # reporter agent
    "report.section", "report.summary",
    # services: profiler, step runtime, librarian, bench
    "data.profile_summary", "util.digest_output", "memory.episode", "eval.judge",
    # utilities
    "util.extract", "util.title",
)

ROLE_TIERS: dict[str, Tier] = {
    "intake.classify": "cheap", "intake.clarify": "cheap", "chat.answer": "strong",
    "plan.draft": "frontier", "plan.repair": "strong", "method.select": "strong",
    "plan.review": "judge", "review.critique": "judge", "review.grounding": "judge",
    "knowledge.route": "cheap", "knowledge.digest": "cheap", "knowledge.synthesize": "strong",
    "specialist.reason": "strong", "design.schema": "strong", "code.write": "strong", "code.repair": "strong",
    "report.section": "strong", "report.summary": "cheap",
    "data.profile_summary": "cheap", "util.digest_output": "cheap", "memory.episode": "cheap", "eval.judge": "judge",
    "util.extract": "cheap", "util.title": "cheap",
}

# Roles whose reply must be one JSON object (the facade validates, retries once
# with a nudge, and asks for JSON mode where the provider supports it).
JSON_ROLES = frozenset({
    "intake.classify", "intake.clarify", "plan.draft", "plan.repair", "method.select", "plan.review",
    "review.critique", "review.grounding", "knowledge.route", "knowledge.digest", "design.schema",
    "data.profile_summary", "memory.episode", "eval.judge", "util.extract",
})

# Failure-policy classes (validated in schema.py):
SKIPPABLE_ROLES = frozenset({                  # on_exhausted="skip_item": drop that item, listed in the run
    "knowledge.digest",                        # one source dropped from the evidence
    "review.grounding",                        # one judge batch: its claims stay "unjudged", never "passed"
    "report.section",                          # one section: a gap banner
    "data.profile_summary",                    # the raw profile is shown without semantic labels
    "memory.episode",                          # the episode is stored with structured fields only
    "eval.judge",                              # one benchmark task left unjudged
    "util.extract",                            # one extraction item
})
# Per-item roles where every item skipped must fail the step instead of shipping a hollow result.
ALL_SKIPPED_RAISES = frozenset({"report.section", "knowledge.digest"})
DEGRADABLE_ROLES: dict[str, str] = {           # on_exhausted="degrade": the NAMED deterministic degradation
    "intake.classify": "rules_classification",       # keyword/size rules pick the tier; the owner confirms
    "intake.clarify": "ask_generic_questions",       # the fixed clarification template, as buttons
    "method.select": "owner_choice_gate",            # owner picks a table option; timeout → tie order, flagged
    "plan.review": "unreviewed_plan_banner",         # the plan goes to the gate marked "not reviewed"; auto-approve off
    "review.critique": "unreviewed_output_banner",   # the deliverable is marked "not reviewed"; the report gate becomes manual
    "knowledge.route": "rules_routing",              # the static route table (docs/TRD.md §Knowledge routing)
    "util.digest_output": "head_tail_truncation",    # head + tail of a large tool output, marked truncated
    "report.summary": "first_paragraph_summary",
    "util.title": "timestamp_title",
}
MUST_RAISE_ROLES = frozenset({                 # on_exhausted must be "raise"
    "chat.answer", "plan.draft", "plan.repair", "knowledge.synthesize", "specialist.reason", "design.schema",
    "code.write", "code.repair",
})

# Step-runtime turn roles (ADR-0014): carried as native tool use when every engine of the chain is a native-tools provider.
TURN_ROLES = frozenset({"specialist.reason", "code.write", "code.repair"})

assert set(ROLE_TIERS) == set(ROLES), "every role has exactly one tier"
assert set(SKIPPABLE_ROLES) | set(DEGRADABLE_ROLES) | MUST_RAISE_ROLES == set(ROLES), "every role has a policy class"
assert not (set(SKIPPABLE_ROLES) & set(DEGRADABLE_ROLES)), "a role has one policy class"
assert not (MUST_RAISE_ROLES & (set(SKIPPABLE_ROLES) | set(DEGRADABLE_ROLES))), "must-raise roles never skip or degrade"
assert ALL_SKIPPED_RAISES <= SKIPPABLE_ROLES and JSON_ROLES <= set(ROLES)
assert TURN_ROLES <= MUST_RAISE_ROLES
