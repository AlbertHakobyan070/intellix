"""The plan validator (docs/contracts/M3a.md section 5; M3a-D21, M3a-D22, M3a-D38, M3a-D46).

Contract:
- `validate_plan(plan, *, catalogue, context, engines)` returns every violation of V001-V003 and V005-V022 as a tuple of
  `PlanViolation`, sorted by `(code, step or "", message)` with identical entries once. It raises `ValueError` when
  `engines_pin(engines) != plan.pins.engines_snapshot`. It collects, it never stops at the first one, and it changes nothing.
  V004 (artifact kinds) is checked at link time by the compiler, which builds the `PlanViolation` itself: a built plan
  holds no kind on an input, so there is nothing for the validator to compare.
- `PlanViolation.code` is `^[VCW][0-9]{3}$`: V for this validator, C and W for the compiler (section 4.8). `step` is a plan step
  id, or None for the plan.
- `engines_pin(snapshot)` is `digest(snapshot.model_dump(mode="json", exclude={"resolved_at"}, exclude_defaults=True))`.
- `step_roles(step, context)` is the V015/V016 role set of a step: the sorted union of the agent's roles, the roles of a tool
  step's service and of each granted tool, the kind's roles, `critic_spec` when the step has a critic and `critic_grounding`
  for `critic.grounding`. At T2 and T3, V016 also checks plan.draft, plan.repair and plan.review at plan level (step None);
  `step_roles` never adds them.
- V015 under `local_only` skips one (tool, role) pair of `V015_EXEMPT`: `data.profile_summary` of a step whose own tool
  is `profiler.profile` (the data card's one step). Its failure policy is skip_item (the raw profile is shown), the facade
  refuses every cloud engine under `local_only`, and the profiler calls no model today, so the step needs no local engine
  for it (F6, the owner's session of 2026-11-26; M3a section 5's note of that date). Every other role, skippable or not
  (`knowledge.digest` of a `knowledge.ask` tool step, any role an agent, a grant or a critic brings), still needs one.
- Tool levels, reach and profiles are read from `context` with `fnmatch.fnmatchcase`; the first match of `tool_levels` and of
  `tool_forwards_to` wins. A tool step's own `tool` counts as a grant in V006, V007, `side_effect_max`, V020 and nowhere else
  in this module (V005 and V019 read the grants only).
- A `$steps.` or `$prereg.` reference is a whole string at any depth of an `args` dict or of the pre-registration. A step id
  holds dots, so a reference is resolved by the step id that is a dot-prefix of it (V002 keeps that unique).
- V022 (docs/contracts/M6.md section 2.3, M6-D45): a `knowledge` step's `args` parse as `KnowledgeArgs` (1 to
  `MAX_SUB_QUESTIONS` sub-questions with unique ids, `argus` "never" by default; no other key); its outputs are exactly the
  `evidence_<id>` names, each of kind `evidence.json`; and when its `origin` names a catalogue cookbook (by id), `args.argus`
  is not looser than that cookbook's `knowledge.argus` (never < allowed_for_current_fact = current_fact < allowed; a cookbook
  that writes no `argus` has the spec's default "never"). A step with no origin, or whose origin cookbook is not in the
  catalogue, has no cookbook bound. Args that do not parse give one violation per parse error and no output or bound check.

Pure: no I/O, no clock, no randomness, no LLM."""
from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator

from ds_agents.engines.schema import EngineSpec, EnginesSnapshot
from ds_agents.knowledge.router import MAX_SUB_QUESTIONS, SubQuestion
from ds_agents.tools.registry import declaration

from .canonical import digest, round_computed
from .catalogue import Catalogue
from .conditions import paths
from .ir import Frozen, MethodChoice, PlanRevision, Preregistration, Step
from .policy import PolicyContext

__all__ = ["KnowledgeArgs", "PlanViolation", "engines_pin", "step_roles", "validate_plan"]

_LEVELS = ("L0", "L1", "L2", "L3", "L4")
_EXECUTORS = ("agent_task", "knowledge", "free", "map", "reduce")
_RETENTION_PREFIXES = ("claude-fable-", "claude-mythos-")
_RUBRIC = re.compile(r"^skills/([^/]+)/rubrics/[^/]+\.md$")
_TABLE_PATH = re.compile(r"^skills/([^/]+)/tables/([^/]+\.csv)$")
V015_EXEMPT = frozenset({("profiler.profile", "data.profile_summary")})   # F6: (step.tool, role) pairs V015 skips, docstring
_ARGUS_RANK = {"never": 0, "current_fact": 1, "allowed_for_current_fact": 1, "allowed": 2}   # V022: args.argus vs knowledge.argus


class PlanViolation(Frozen):
    code: Annotated[str, Field(pattern=r"^[VCW][0-9]{3}$")]
    step: str | None = None                     # plan step id, or None for the plan
    message: str


class KnowledgeArgs(Frozen):
    """A `knowledge` step's `args` (M6-D45): what V022 parses and the runner validates first (`bad_sub_questions`)."""
    sub_questions: Annotated[tuple[SubQuestion, ...], Field(min_length=1, max_length=MAX_SUB_QUESTIONS)]
    argus: Literal["never", "current_fact", "allowed"] = "never"

    @model_validator(mode="after")
    def _unique_ids(self) -> KnowledgeArgs:
        ids = [q.id for q in self.sub_questions]
        if len(set(ids)) != len(ids):
            raise ValueError("sub-question ids are not unique")
        return self


def engines_pin(snapshot: EnginesSnapshot) -> str:
    return digest(snapshot.model_dump(mode="json", exclude={"resolved_at"}, exclude_defaults=True))


# --- helpers ---------------------------------------------------------------------------------------------------------------


def _first(table: tuple[tuple[str, str], ...], name: str) -> str | None:
    return next((value for pattern, value in table if fnmatch.fnmatchcase(name, pattern)), None)


def _strings(value: Any) -> Iterator[str]:
    """Every str value at any depth of a dict, list or tuple (keys are not read)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _own_args(step: Step) -> Iterator[dict[str, Any]]:
    yield step.args
    for check in step.checks:
        yield check.args


def _ancestors(by_id: Mapping[str, Step], step_id: str) -> set[str]:
    found: set[str] = set()
    todo = list(by_id[step_id].depends_on) if step_id in by_id else []
    while todo:
        name = todo.pop()
        if name in found or name not in by_id:
            continue
        found.add(name)
        todo.extend(by_id[name].depends_on)
    found.discard(step_id)
    return found


def _descendants(steps: tuple[Step, ...], step_id: str) -> set[str]:
    found: set[str] = set()
    todo = [step_id]
    while todo:
        head = todo.pop()
        for step in steps:
            if head in step.depends_on and step.id not in found:
                found.add(step.id)
                todo.append(step.id)
    return found


def step_roles(step: Step, context: PolicyContext) -> tuple[str, ...]:
    roles = context.step_roles
    found: set[str] = set(roles.kinds.get(step.kind, ()))
    if step.agent is not None:
        found.update(roles.agents.get(step.agent, ()))
    if step.tool is not None:
        found.update(roles.tools.get(step.tool, ()))
    for grant in step.tools:
        found.update(roles.tools.get(grant.name, ()))
    if step.critic is not None:
        found.update(roles.critic_spec)
    if step.id == "critic.grounding":
        found.update(roles.critic_grounding)
    return tuple(sorted(found))


def _reached_tools(step: Step) -> tuple[str, ...]:
    """The grants' names and the step's own tool, sorted, once."""
    return tuple(sorted({g.name for g in step.tools} | ({step.tool} if step.tool else set())))


def _levelled(step: Step, context: PolicyContext) -> dict[str, str]:
    """Tool name -> level over the grants (their own level) and the tool step's `tool` (from `tool_levels`, absent if none)."""
    found = {g.name: g.level for g in step.tools}
    if step.tool is not None:
        level = _first(context.tool_levels, step.tool)
        if level is not None:
            found[step.tool] = level
    return found


def _retains(spec: EngineSpec) -> bool:
    return (spec.model or "").split("/", 1)[-1].removeprefix("anthropic.").startswith(_RETENTION_PREFIXES)


def _is_local(spec: EngineSpec, context: PolicyContext) -> bool:
    cloud_id = spec.model is not None and spec.model.endswith((":cloud", "-cloud"))
    return context.provider_locality.get(spec.provider) == "local" and not cloud_id


def _ref_problem(rest: str, *, reader_ancestors: set[str] | None, reader: str | None, by_id: Mapping[str, Step],
                 fact: bool) -> str | None:
    """Why the reference `<plan step id>.<output>[.<more>]` does not resolve, or None."""
    matches = [i for i in by_id if rest == i or rest.startswith(i + ".")]
    if not matches:
        return "names no step of the plan"
    target = max(matches, key=len)
    if reader_ancestors is None:
        return "has no lock step to read it"
    if target == reader or target not in reader_ancestors:
        return f"names {target}, which is not an ancestor of {reader}"
    tail = rest[len(target) + 1:].split(".") if rest != target else []
    output = next((o for o in by_id[target].outputs if tail and o.name == tail[0]), None)
    if output is None:
        return f"names no output of {target}"
    if (len(tail) > 1 or fact) and not output.kind.endswith(".json"):
        return f"reads into {target}.{output.name}, whose kind {output.kind} is not json"
    if output.kind == "method_choice.json" and len(tail) > 1 and tail[1] not in MethodChoice.model_fields:
        return f"reads {tail[1]}, which is not a field of a method choice"
    return None


# --- the validator ---------------------------------------------------------------------------------------------------------


def validate_plan(plan: PlanRevision, *, catalogue: Catalogue, context: PolicyContext,
                  engines: EnginesSnapshot) -> tuple[PlanViolation, ...]:
    if engines_pin(engines) != plan.pins.engines_snapshot:
        raise ValueError("the engines snapshot is not the one this plan pins")
    out: list[PlanViolation] = []

    def add(code: str, step: str | None, message: str) -> None:
        out.append(PlanViolation(code=code, step=step, message=message))

    steps = plan.steps
    by_id: dict[str, Step] = {}
    for step in steps:
        by_id.setdefault(step.id, step)
    position: dict[str, int] = {}
    for index, step in enumerate(steps):
        position.setdefault(step.id, index)
    ancestors = {i: _ancestors(by_id, i) for i in by_id}

    # V001 cycle and order
    left = {s.id for s in steps}
    while True:
        ready = {i for i in left if not (set(by_id[i].depends_on) & left - {i}) and i not in by_id[i].depends_on}
        if not ready:
            break
        left -= ready
    if left:
        add("V001", None, "cycle: steps in a cycle or behind one: " + ", ".join(sorted(left)))
    for index, step in enumerate(steps):
        for dep in step.depends_on:
            if dep not in position:
                add("V001", step.id, f"order: {step.id} depends on {dep}, which is not a step of the plan")
            elif position[dep] >= index:
                add("V001", step.id, f"order: {step.id} depends on {dep}, which does not come before it in plan order")

    # V002 unique ids, no dot-prefix
    for name in sorted({s.id for s in steps if sum(1 for t in steps if t.id == s.id) > 1}):
        add("V002", name, f"duplicate step id {name}")
    for short in sorted(by_id):
        for long in sorted(by_id):
            if long.startswith(short + "."):
                add("V002", short, f"step id {short} is a dot-prefix of {long}")

    run_inputs = {i.name for i in plan.inputs}
    for step in steps:
        # V003 inputs bound
        for binding in step.inputs:
            head, _, name = binding.source.rpartition(".")
            if head == "run":
                if name not in run_inputs:
                    add("V003", step.id, f"input {binding.name} is bound to {binding.source}, which is not a plan input")
            elif head not in by_id:
                add("V003", step.id, f"input {binding.name} is bound to {binding.source}, which is not a step of the plan")
            elif head not in ancestors[step.id]:
                add("V003", step.id, f"input {binding.name} is bound to {binding.source}, and {head} is not an ancestor")
            elif name not in {o.name for o in by_id[head].outputs}:
                add("V003", step.id, f"input {binding.name} is bound to {binding.source}, and {head} has no output {name}")

        # V005 grants against the agent's profile
        if step.agent is not None:
            for grant in step.tools:
                # an L4 grant also needs the agent in l4_agents (M5a section 5): the profile lists the L4 tools by name
                if grant.level == "L4" and step.agent not in context.l4_agents:
                    add("V005", step.id, f"agent {step.agent} may not hold the L4 tool {grant.name}")
                elif not any(fnmatch.fnmatchcase(grant.name, p) for p in context.agent_tools.get(step.agent, ())):
                    add("V005", step.id, f"agent {step.agent} may not hold the tool {grant.name}")

        # V006 levels
        levels = _levelled(step, context)
        if step.tool is not None and step.tool not in levels:
            add("V006", step.id, f"no level for tool {step.tool}")
        if levels:
            top = max(levels.values(), key=_LEVELS.index)
            if _LEVELS.index(step.side_effect_max) < _LEVELS.index(top):
                add("V006", step.id, f"side_effect_max {step.side_effect_max} is below {top}, the level of a tool of the step")

        # V007 gates
        l3 = sorted(n for n, lv in levels.items() if lv == "L3")
        gate = step.gate
        if l3 and not (gate is not None and gate.kind == "approve_l3" and gate.when == "before"):
            add("V007", step.id, "L3 tools " + ", ".join(l3) + " need a before-gate of kind approve_l3")
        l4 = sorted(n for n, lv in levels.items() if lv == "L4")
        if l4 and step.side_effect_max != "L4":
            add("V007", step.id, "L4 tools " + ", ".join(l4) + " need side_effect_max L4")

        # V009 checks
        for check in step.checks:
            if check.id not in catalogue.checks:
                add("V009", step.id, f"check {check.id} is not in the catalogue")

        # V010 content
        for skill in step.skills:
            if skill not in catalogue.packs:
                add("V010", step.id, f"skill {skill} is not a loaded pack")
        for output in step.outputs:
            if output.schema_id is not None and output.schema_id not in catalogue.schema_ids:
                add("V010", step.id, f"output {output.name} has schema {output.schema_id}, which is not in the catalogue")
        if step.tool == "tables.evaluate" and isinstance(step.args.get("table"), str):
            named = _TABLE_PATH.match(step.args["table"])
            key = named.group(2) if named else step.args["table"]
            table = catalogue.tables.get(key)
            if table is None:
                add("V010", step.id, f"table {key} is not in the catalogue")
            elif named and table.pack != named.group(1):
                add("V010", step.id, f"table {key} is in pack {table.pack}, not {named.group(1)}")
        if step.critic is not None:
            named = _RUBRIC.match(step.critic.rubric)
            pack = catalogue.packs.get(named.group(1)) if named else None
            if pack is None or step.critic.rubric not in pack.rubrics:
                add("V010", step.id, f"rubric {step.critic.rubric} is not in a loaded pack")

        # V013 free steps
        if step.kind == "free":
            if not (step.gate is not None and step.gate.kind == "review" and step.gate.when == "after"):
                add("V013", step.id, "a free step needs an after-gate of kind review")
            if _LEVELS.index(step.side_effect_max) > _LEVELS.index("L2"):
                add("V013", step.id, f"a free step is limited to L2, not {step.side_effect_max}")

        # V019 sandbox image
        sandboxed = any(fnmatch.fnmatchcase(g.name, "sandbox.exec*") for g in step.tools) or step.tool == "profiler.profile"
        if sandboxed and not any(n == "ds-py" for n, _ in plan.pins.images):
            add("V019", step.id, "a sandbox.exec grant runs in image ds-py, which plan.pins.images does not hold")

    # V008 pre-registration
    prereg = plan.preregistration
    lockers = [s.id for s in steps if s.requires_lock]
    for step in steps:
        if step.confirmatory and prereg is None:
            add("V008", step.id, "a confirmatory step needs a preregistration")
        if step.requires_lock and not step.confirmatory:
            add("V008", step.id, "a requires_lock step is confirmatory")
    if len(lockers) > 1:
        add("V008", None, "at most one step requires the lock, found " + ", ".join(lockers))

    # V011 budgets
    def cap(value: float | int) -> Decimal:
        return Decimal(repr(round_computed(float(Decimal("0.85") * Decimal(repr(value))))))

    for field in ("usd", "tool_calls", "sandbox_cpu_s"):
        total = sum((Decimal(repr(getattr(s.budget, field))) for s in steps), Decimal(0))
        limit = cap(getattr(plan.budgets, field))
        if total > limit:
            add("V011", None, f"{field}: the steps need {format(total, 'f')}, above 0.85 x budget = {format(limit, 'f')}")
    memo: dict[str, int] = {}

    def path_wall(name: str, seen: frozenset[str]) -> int:
        if name not in memo:
            deps = [d for d in by_id[name].depends_on if d in by_id and d not in seen and d != name]
            memo[name] = by_id[name].budget.wall_s + max((path_wall(d, seen | {name}) for d in deps), default=0)
        return memo[name]

    longest = max((path_wall(i, frozenset()) for i in by_id), default=0)
    wall_limit = cap(plan.budgets.wall_s)
    if Decimal(longest) > wall_limit:
        add("V011", None, f"wall_s: the longest path needs {longest}, above 0.85 x budget = {format(wall_limit, 'f')}")

    # V012 T1 executor: at most one, and none only when every step is a tool step (M4b Revision 30 item 1, the data card)
    if plan.tier == "T1":
        executors = [s.id for s in steps if s.kind in _EXECUTORS]
        if len(executors) > 1 or (not executors and any(s.kind != "tool" for s in steps)):
            add("V012", None, f"T1 needs one executor step, or only tool steps, found {len(executors)} executors")

    # V014 deliverable
    if not any(o.deliverable for s in steps for o in s.outputs):
        add("V014", None, "the plan has no deliverable output")

    # V015 / V016 engines; at T2 and T3 the runtime calls method.select on a tables.evaluate tie (M5a Revision 16, M5-3 ruling 17)
    for step in steps:
        selects = plan.tier in ("T2", "T3") and step.tool == "tables.evaluate"
        for role in sorted({*step_roles(step, context), *(("method.select",) if selects else ())}):
            binding = engines.roles.get(role)
            if plan.data_policy == "local_only" and (step.tool, role) not in V015_EXEMPT:
                if binding is None:
                    add("V015", step.id, f"no local engine for role {role}: the snapshot has no binding")
                elif not any(_is_local(e, context) for e in (binding.primary, *binding.fallbacks)):
                    add("V015", step.id, f"no local engine for role {role}")
                elif binding.grounding is not None and context.provider_locality.get(binding.grounding.provider) != "local":
                    provider = binding.grounding.provider
                    add("V015", step.id, f"no local engine for role {role}: grounding provider {provider} is not local")
            if context.no_retention and binding is not None:
                for spec in (binding.primary, *binding.fallbacks):
                    if _retains(spec):
                        add("V016", step.id, f"role {role} binds {spec.model}, which requires data retention")
    # M5a Revision 19 ruling 5 (M5-4 ruling 39): the planner's and the plan judge's roles, at plan level
    if plan.tier in ("T2", "T3") and context.no_retention:
        for role in ("plan.draft", "plan.repair", "plan.review"):
            binding = engines.roles.get(role)
            if binding is not None:
                for spec in (binding.primary, *binding.fallbacks):
                    if _retains(spec):
                        add("V016", None, f"role {role} binds {spec.model}, which requires data retention")

    # V017 outcome-blind profiling
    if prereg is not None and prereg.outcome_blind_profile:
        free_of_lock = set(lockers[:1]) | (_descendants(steps, lockers[0]) if lockers else set())
        for step in steps:
            if step.tool == "profiler.profile" and step.id not in free_of_lock and step.args.get("outcome_blind") is not True:
                add("V017", step.id, "a profile before the lock needs args.outcome_blind true")

    # V018 late references and V021 $prereg
    for step in steps:
        for path in (paths(step.when) if step.when is not None else ()):
            if path.startswith("steps."):
                problem = _ref_problem(path[6:], reader_ancestors=ancestors[step.id], reader=step.id, by_id=by_id, fact=True)
                if problem:
                    add("V018", step.id, f"when path {path} {problem}")
        for args in _own_args(step):
            for text in _strings(args):
                if text.startswith("$steps."):
                    problem = _ref_problem(text[7:], reader_ancestors=ancestors[step.id], reader=step.id, by_id=by_id, fact=False)
                    if problem:
                        add("V018", step.id, f"reference {text} {problem}")
                if text.startswith("$prereg."):
                    first = text[len("$prereg."):].split(".")[0]
                    if not step.confirmatory:
                        add("V021", step.id, f"reference {text} is in a step that is not confirmatory")
                    if first not in Preregistration.model_fields and first not in (prereg.locked if prereg is not None else {}):
                        add("V021", step.id, f"reference {text} names no field or locked key of the preregistration")
    if prereg is not None:
        lock = lockers[0] if lockers else None
        reader = ancestors[lock] if lock is not None else None
        for text in _strings(prereg.model_dump(mode="json")):
            if text.startswith("$steps."):
                problem = _ref_problem(text[7:], reader_ancestors=reader, reader=lock, by_id=by_id, fact=True)
                if problem:
                    add("V018", None, f"preregistration value {text} {problem}")

    # V020 fail-closed (M3b-D6): a grant or a tool step whose tool has no declaration in the tool registry
    for step in steps:
        for name in _reached_tools(step):
            if declaration(name) is None:
                add("V020", step.id, f"tool {name} has no declaration")

    # V020 reach beyond the PC
    if plan.data_policy == "local_only":
        for step in steps:
            for name in _reached_tools(step):
                reach = _first(context.tool_forwards_to, name)
                if reach in ("cloud", "shared_vault") or (
                        reach is not None and context.provider_locality.get(reach.removeprefix("provider:")) != "local"):
                    add("V020", step.id, f"tool {name} reaches {reach}")

    # V022 knowledge steps (M6-D45)
    for step in steps:
        if step.kind != "knowledge":
            continue
        try:
            args = KnowledgeArgs.model_validate(step.args)
        except ValidationError as error:
            problems = error.errors()
            item_failed = any(p["loc"][:1] == ("sub_questions",) and len(p["loc"]) > 1 and isinstance(p["loc"][1], int)
                              for p in problems)
            for problem in problems:
                if item_failed and problem["type"] == "too_short" and tuple(problem["loc"]) == ("sub_questions",):
                    continue                    # pydantic's count after the failed items drop out, not the owner's count
                where = ".".join(str(part) for part in problem["loc"]) or "args"
                add("V022", step.id, f"args do not parse: {where}: {problem['msg']}")
            continue
        names = sorted(f"evidence_{q.id}" for q in args.sub_questions)
        if sorted(o.name for o in step.outputs) != names:
            add("V022", step.id, "outputs are not exactly " + ", ".join(names))
        for output in step.outputs:
            if output.kind != "evidence.json":
                add("V022", step.id, f"output {output.name} has kind {output.kind}, not evidence.json")
        loaded = catalogue.cookbooks.get(step.origin.cookbook) if step.origin is not None else None
        if loaded is not None and _ARGUS_RANK[args.argus] > _ARGUS_RANK[loaded.spec.knowledge.argus]:
            add("V022", step.id, f"args.argus {args.argus} is looser than cookbook {loaded.spec.id}'s knowledge.argus "
                                 f"{loaded.spec.knowledge.argus}")

    return tuple(sorted(set(out), key=lambda v: (v.code, v.step or "", v.message)))
