"""``dsa plan compile REQUEST [--selection FILE] [--root DIR]`` (docs/contracts/M3a.md section 8; M3-2 step C).

Contract:
- ``register(subparsers)`` is found by M1's ``cli_*`` loader (docs/contracts/M1.md section 10.1). The handler returns the exit
  code: 0 compiled; 1 ``needs_answers``, ``invalid`` or ``no_t1_candidate``; 2 a usage error, an unreadable or invalid request,
  selection or snapshot, or a ``--root`` that ``load_catalogue`` refuses (one line per problem on stderr, no traceback).
- ``REQUEST`` is a YAML file read with the content YAML subset and validated against ``CompileRequestFile``. Its
  ``engines_snapshot`` is the path of a resolved ``EnginesSnapshot`` JSON file, relative to ``REQUEST``. ``--selection`` is a
  ``PlannerSelection`` JSON file and replaces the request's ``selection``. With no selection at all, a ``classification`` of tier
  T1 goes through ``t1_selection`` (no candidate prints ``{"status": "no_t1_candidate"}`` and exits 1); anything else is exit 2:
  T2 and T3 never call the planner here.
- ``--root`` is the content root. Its default is the parent of ``paths().cookbooks``.
- stdout is ``json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False)``. Catalogue issues go to stderr, one per line,
  as ``path:line: code message`` (``path: code message`` without a line).

The policy context is the shipped policy defaults plus the real tier caps (the packaged ledger kinds, no database) and the
request's ``provider_locality``, ``no_retention`` and ``gate_policy``. No LLM is called."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from ds_agents.config import paths
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import Compiled, CompileRequest, compile_plan
from ds_agents.plan.content import ContentError, ContentIssue, normalise_text, parse_yaml, pydantic_issues
from ds_agents.plan.ir import (
    ArtifactKind,
    DataPolicy,
    Frozen,
    GatePolicy,
    ImageDigestStr,
    Json,
    MethodChoice,
    NameStr,
    ProjectIdStr,
    RunIdStr,
    RunInput,
    Sha256Str,
)
from ds_agents.plan.policy import PolicyContext, load_policy_defaults, load_tier_caps
from ds_agents.plan.selection import Classification, PlannerSelection, t1_selection

__all__ = ["CompileRequestFile", "register"]


class RunInputFile(Frozen):                                 # the alias is derived: art://<project>/<run_id>/_run/<name>
    name: NameStr
    kind: ArtifactKind
    sha256: Sha256Str


class CompileRequestFile(Frozen):
    run_id: RunIdStr = "run_" + "0" * 26
    project: ProjectIdStr
    goal: str
    success_criteria: tuple[str, ...] = ()
    data_policy: DataPolicy
    no_retention: bool = False
    selection: PlannerSelection | None = None
    classification: Classification | None = None
    answers: dict[str, dict[str, Json]] = {}
    choices: tuple[MethodChoice, ...] = ()
    inputs: tuple[RunInputFile, ...] = ()
    images: dict[str, ImageDigestStr] = {}
    project_settings: dict[str, Json] = {}
    allow_draft: bool = False
    engines_snapshot: str                                   # a path relative to the request file
    provider_locality: dict[str, Literal["local", "cloud"]] = {}    # no entry: no provider is known to be local
    gate_policy: GatePolicy = GatePolicy(auto_approve_max_usd=0)


class _Refused(Exception):
    """Exit 2: `lines` are the messages for stderr."""

    def __init__(self, *lines: str) -> None:
        super().__init__("\n".join(lines))
        self.lines = lines


def _issue_line(issue: ContentIssue) -> str:
    place = issue.path if issue.line is None else f"{issue.path}:{issue.line}"
    return f"{place}: {issue.code} {issue.message}"


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise _Refused(f"{path.as_posix()}: cannot be read: {error.strerror or error}") from None


def _invalid(path: Path, error: ValidationError) -> _Refused:
    problems = "; ".join(
        ".".join(map(str, item["loc"])) + (": " if item["loc"] else "") + item["msg"]
        for item in error.errors(include_url=False, include_context=False, include_input=False))
    return _Refused(f"{path.as_posix()}: {problems}")


def _model[M: BaseModel](kind: type[M], path: Path) -> M:
    """A JSON file as a model; any problem is `_Refused`, on one line."""
    try:
        return kind.model_validate_json(_read(path))
    except ValidationError as error:
        raise _invalid(path, error) from None


def _load_request(path: Path) -> CompileRequestFile:
    name = path.as_posix()
    try:
        text = normalise_text(_read(path), path=name, require_nfc=False)
        data, marks = parse_yaml(text, path=name, first_line=1)
    except ContentError as error:
        raise _Refused(*(_issue_line(issue) for issue in error.issues)) from None
    try:
        return CompileRequestFile.model_validate(data)
    except ValidationError as error:
        raise _Refused(*(_issue_line(issue) for issue in pydantic_issues(error, path=name, marks=marks))) from None


def _context(file: CompileRequestFile) -> PolicyContext:
    from ds_agents.budget.kinds import load_ledger_kinds  # imported here: ds_agents.budget imports the Postgres driver

    fields = load_policy_defaults()
    wall_caps = fields.pop("wall_caps")
    fields.update(
        gate_policy=file.gate_policy, caps=load_tier_caps(load_ledger_kinds(), wall_caps),
        provider_locality=file.provider_locality, no_retention=file.no_retention)
    return PolicyContext(**fields)


def _plan_compile(args: argparse.Namespace) -> int:
    request_path = Path(args.request)
    file = _load_request(request_path)
    root = Path(args.root) if args.root else paths().cookbooks.parent
    try:
        catalogue = load_catalogue(root)
    except ContentError as error:
        raise _Refused(*(_issue_line(issue) for issue in error.issues)) from None
    for issue in catalogue.issues:
        sys.stderr.write(_issue_line(issue) + "\n")
    snapshot = _model(EnginesSnapshot, request_path.parent / file.engines_snapshot)

    if args.selection is not None:
        selection = _model(PlannerSelection, Path(args.selection))
    elif file.selection is not None:
        selection = file.selection
    elif file.classification is not None and file.classification.tier == "T1":
        selection = t1_selection(file.classification, catalogue)
        if selection is None:
            _emit({"status": "no_t1_candidate"})
            return 1
    else:
        raise _Refused(f"{request_path.as_posix()}: a selection is required: T2/T3 never call the planner here")

    try:
        request = CompileRequest(
            run_id=file.run_id, project=file.project, goal=file.goal, success_criteria=file.success_criteria,
            data_policy=file.data_policy, selection=selection, answers=file.answers, choices=file.choices,
            inputs=tuple(RunInput(name=i.name, kind=i.kind, sha256=i.sha256, alias=f"art://{file.project}/{file.run_id}/_run/{i.name}")
                         for i in file.inputs),
            project_settings=file.project_settings, images=file.images, engines=snapshot, allow_draft=file.allow_draft)
    except ValidationError as error:
        raise _invalid(request_path, error) from None
    result = compile_plan(request, catalogue, _context(file))
    _emit(result.model_dump(mode="json"))
    return 0 if isinstance(result, Compiled) else 1


def _emit(document: dict) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")            # ensure_ascii=False: the console's code page must not decide
    sys.stdout.write(json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _handler(args: argparse.Namespace) -> int:
    try:
        return _plan_compile(args)
    except _Refused as refused:
        for line in refused.lines:
            sys.stderr.write(line + "\n")
        return 2


def register(subparsers: argparse._SubParsersAction) -> None:
    plan = subparsers.add_parser("plan", help="plan commands")
    commands = plan.add_subparsers(dest="plan_cmd", required=True)
    compile_ = commands.add_parser("compile", help="compile a request into a plan revision")
    compile_.add_argument("request", metavar="REQUEST", help="the compile request, a YAML file")
    compile_.add_argument("--selection", metavar="FILE", help="a PlannerSelection JSON file; replaces the request's selection")
    compile_.add_argument("--root", metavar="DIR", help="the content root (default: the parent of the cookbooks directory)")
    compile_.set_defaults(func=_handler)
