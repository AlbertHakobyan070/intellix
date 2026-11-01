"""Engine role ids, their tiers and failure-policy classes — a contract,
no behaviour (ported from ARGUS ``engines/roles.py``, roles rewritten for the
DS team; the catalogue is the one fixed in docs/TRD.md §Engines).

Every LLM call names one of these roles; ``ds_agents_engines.json`` binds each
role to a provider/model through a profile. Unknown role anywhere →
``ValueError`` (never silent); ``schema.py`` validates role ids and
``on_exhausted`` policies against these tables.

Tiers:
- ``cheap``    — routing, extraction, titles, summaries (Haiku 5.5 / a free proxy).
- ``strong``   — specialist reasoning, code, synthesis, report prose (Sonnet 5.5).
- ``frontier`` — plan drafting for workflows and projects (Opus 5.5; Fable 5.1 opt-in).
- ``judge``    — critique and grounding checks; ideally another model family than
                 the writers (``registry.summarize_calls`` warns when it is not).
"""
from __future__ import annotations

from typing import Literal

Tier = Literal["cheap", "strong", "frontier", "judge"]

ROLES: tuple[str, ...] = (
    # intake and conversation
    "intake.classify", "intake.clarify", "chat.answer",
    # planning
    "plan.draft", "plan.review", "plan.repair",
    # knowledge routing and grounded synthesis
    "knowledge.route", "knowledge.synthesize",
    # specialist work
    "specialist.reason", "method.select", "code.write", "code.repair", "data.profile_summary",
    # review
    "review.critique", "review.grounding",
    # reporting
    "report.section", "report.summary",
    # utilities
    "util.extract", "util.title",
)

ROLE_TIERS: dict[str, Tier] = {
    "intake.classify": "cheap", "intake.clarify": "cheap", "chat.answer": "strong",
    "plan.draft": "frontier", "plan.review": "judge", "plan.repair": "strong",
    "knowledge.route": "cheap", "knowledge.synthesize": "strong",
    "specialist.reason": "strong", "method.select": "strong", "code.write": "strong",
    "code.repair": "strong", "data.profile_summary": "cheap",
    "review.critique": "judge", "review.grounding": "judge",
    "report.section": "strong", "report.summary": "cheap",
    "util.extract": "cheap", "util.title": "cheap",
}

# Roles whose reply must be one JSON object (the facade validates, retries once
# with a nudge, and asks for JSON mode where the provider supports it).
JSON_ROLES = frozenset({
    "intake.classify", "plan.draft", "plan.review", "plan.repair", "knowledge.route",
    "method.select", "review.critique", "review.grounding", "util.extract",
})

# Failure-policy classes (validated in schema.py):
SKIPPABLE_ROLES = frozenset({                  # on_exhausted="skip_item": drop that item
    "review.grounding",                        # one judge batch → its claims are marked "unjudged"
    "report.section",                          # one section → the report shows a gap banner
    "data.profile_summary",                    # one dataset summary → the raw profile is shown instead
    "util.extract",                            # one extraction item
})
DEGRADABLE_ROLES: dict[str, str] = {           # on_exhausted="degrade": the NAMED deterministic degradation
    "intake.classify": "rules_classification",       # keyword/size rules pick the tier; the owner confirms
    "intake.clarify": "ask_generic_questions",       # the fixed clarification template
    "knowledge.route": "rules_routing",              # the static routing table in docs/TRD.md §Knowledge routing
    "plan.review": "unreviewed_plan_banner",         # the plan goes to the gate marked "not reviewed"
    "review.critique": "unreviewed_output_banner",   # the deliverable ships marked "not reviewed"
    "report.summary": "first_paragraph_summary",
    "util.title": "timestamp_title",
}
MUST_RAISE_ROLES = frozenset({                 # on_exhausted must be "raise"
    "chat.answer", "plan.draft", "plan.repair", "knowledge.synthesize", "specialist.reason",
    "method.select", "code.write", "code.repair",
})

assert set(ROLE_TIERS) == set(ROLES), "every role has exactly one tier"
assert not (set(SKIPPABLE_ROLES) & set(DEGRADABLE_ROLES)), "a role has one policy class"
assert not (MUST_RAISE_ROLES & (set(SKIPPABLE_ROLES) | set(DEGRADABLE_ROLES))), "must-raise roles never skip or degrade"
