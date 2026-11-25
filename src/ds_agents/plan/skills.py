"""Skill packs: the SKILL.md front matter, the load rules and the pack digest (docs/contracts/M3a.md sections 2.5, 2.6, 2.8;
M3a-D5).

Contract:
- `PackSpec` is the front matter of SKILL.md, field for field; `PackSpec.model_json_schema()` is
  contracts/schemas/skill_pack.v1.json.
- `load_pack(path, *, root)` reads one pack directory `skills/<area>.<name>` and returns a `LoadedPack`, or raises `ContentError`
  with every issue found anywhere in the pack: SKILL.md (L001 to L006), the tables (L001, L005, L010, L011), checks/checks.yaml
  (L001 to L003 and L014) and the schema templates (L005), file names and links (L005). An unreadable file raises `OSError`.
- What the pack covers: SKILL.md and every regular file under `tables/`, `checks/`, `templates/` and `rubrics/`, recursively. Any
  path with a segment that starts with `.` or equals `__pycache__`, and any file ending in `.pyc` or `.pyo`, is skipped. A
  covered path outside `[A-Za-z0-9_./-]` and a symbolic link are L005. Every `provides` entry is a pack-relative POSIX path of a
  covered file. The pack `name` is its directory. `applies_when` is parsed and its roots are checked (L006), never evaluated.
- The pack digest is `digest({"files": [[<path>, <sha256>], ...]})` sorted by path in code-point order; a file's sha256 is of its
  normalised UTF-8 text when its lower-case suffix is a text suffix (content.content_sha256), else of its raw bytes.
- `checks.yaml` (M5a 6.2; Revision 16's M5-2 rulings 6 and 22, N2): M3a's id, mapping and two-default checks run first, with
  their messages; only an entry that passed them is validated as `CheckEntry` (its `BIND` bindings included), each error L014
  at the failing key, or at the entry's key when a field is missing. `optional_binds` (M5b Revision 18 F8) names binds of the
  entry, each a `$artifact` or `$dataset` one (else L014 at the entry's key), that resolve to null on a step that neither takes
  nor declares an output of that name (`checks.binds`). Its `entry` names a file `checks/<module>.py` of the pack
  (L014 at `entry`). A `skip_when` that holds `$` is L006 at its key before it is parsed; then it must parse, read only the roots
  `artifact` and `args`, and for a floor id (`is_floor`: `stat.srm` and every `leak.*`, M5-D7) only `args` and paths under
  `artifact.profile.` (L006). `CheckInfo` keeps the two defaults as written (None when absent) and the validated `entry`.
  The tables of a pack are the
  `tables/*.csv` files, the rubrics the `rubrics/*.md` files and the schema ids the `$id`s of `templates/*.schema.json`; each
  directly under its directory, as the cookbook's paths name them.
- `LoadedPack.templates` keeps, for each schema id exactly one template declares, that template's normalised text (the bytes
  the digest hashed, CRLF as LF), so a check validates against the pinned content (M5-2 ruling 13); it is parsed where used.

Reads one pack directory; no other I/O."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator

from .canonical import digest
from .conditions import ROOTS, ConditionSyntaxError, parse, paths, validate_roots
from .content import (
    MAX_DEPTH,
    ContentError,
    ContentIssue,
    Marks,
    content_sha256,
    issue_at,
    new_issue,
    normalise_text,
    parse_yaml,
    pydantic_issues,
    sha256_hex,
)
from .cookbooks import TABLE_PATH, front_matter_end, refuse_links, relative_path
from .ir import CHECK_ID, SCHEMA_ID, Frozen, Json, NameStr, SemverStr, Sha256Str
from .tables import DecisionTable, parse_table

__all__ = ["BIND", "CheckEntry", "CheckInfo", "LoadedPack", "PackSpec", "Provides", "is_floor", "load_pack"]

PACK_NAME = r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"
ON_FAIL_DEFAULTS = ("retry", "gate", "abort", "warn")
SCHEMA_PREFIX = "art-contract:"
SKIP_ROOTS = ("artifact", "args")                       # M5a 6.2: what a skip_when reads
BIND = (r"^\$(?:artifact\.[a-z][a-z0-9_]*(?:\.[A-Za-z0-9_]+)*|dataset\.[a-z][a-z0-9_]*|args\.[a-z][a-z0-9_]*|run\.seed)$")
_PACK_DIRS = ("tables", "checks", "templates", "rubrics")
_PATH_CHARS = re.compile(r"[A-Za-z0-9_./-]+")
_PROVIDED = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")


class Provides(Frozen):
    tables: tuple[str, ...] = ()       # pack-relative POSIX paths
    checks: tuple[str, ...] = ()
    rubrics: tuple[str, ...] = ()
    templates: tuple[str, ...] = ()


class PackSpec(Frozen):                # the SKILL.md front matter; its schema is skill_pack.v1.json
    name: Annotated[str, Field(pattern=PACK_NAME)]      # equals the directory name
    version: SemverStr
    description: str
    provides: Provides
    loads_for: tuple[str, ...] = ()
    desk: str | None = None
    applies_when: str | None = None    # a condition over ROOTS (parsed, not evaluated in M3a)


class CheckEntry(Frozen):              # check_entry.v1.json; one entry of skills/<pack>/checks/checks.yaml (M5a 6.2)
    entry: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*:[a-z_][a-z0-9_]*$")]   # <module of checks/>:<function>
    binds: dict[NameStr, Annotated[str, Field(pattern=BIND)]] = {}
    optional_binds: tuple[NameStr, ...] = ()   # M5b Revision 18 F8: $artifact/$dataset binds null when the step lacks the name
    args: dict[NameStr, Json] = {}     # defaults; an acceptance entry's args override them by name
    on_fail_default: Literal["retry", "gate", "abort", "warn"] = "retry"
    blocking_default: bool = True
    kind: Literal["check", "estimator"] = "check"
    skip_when: str | None = None       # COOKBOOKS 3.2 condition, roots {"artifact", "args"}, no "$"
    citation: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def _optional_binds(self) -> Self:
        wrong = [n for n in self.optional_binds if not self.binds.get(n, "").startswith(("$artifact.", "$dataset."))]
        if wrong:
            raise ValueError(f"optional_binds {', '.join(wrong)}: each must name a $artifact or $dataset bind of the entry")
        return self


class CheckInfo(Frozen):
    id: str                            # CHECK_ID
    pack: str
    on_fail_default: Literal["retry", "gate", "abort", "warn"] | None = None
    blocking_default: bool | None = None
    entry: CheckEntry | None = None    # a pack's entry as validated (M5a 6.2); None for a platform check


def is_floor(check_id: str) -> bool:
    """A floor id (M5-D7): `stat.srm` and every `leak.*`."""
    return check_id == "stat.srm" or check_id.startswith("leak.")


class LoadedPack(Frozen):
    spec: PackSpec
    digest: Sha256Str
    path: str                          # "skills/<pack>"
    checks: tuple[CheckInfo, ...]      # from checks/checks.yaml if present, sorted by id
    tables: tuple[str, ...]            # table keys (basenames), sorted
    rubrics: tuple[str, ...]           # "skills/<pack>/rubrics/<file>.md", sorted
    schema_ids: tuple[str, ...]        # from templates/*.schema.json whose "$id" is "art-contract:<SCHEMA_ID>", sorted
    templates: dict[str, str] = {}     # schema id -> its template's text, from the bytes the digest hashed (M5-2 ruling 13)


# --- reading the files ----------------------------------------------------------------------------------------------------------


def _walk(entry: Path, inner: str, rel: str, found: dict[str, bytes], issues: list[ContentIssue]) -> None:
    """Collect the bytes of `entry` and, for a directory, of everything below it. `inner` is its pack-relative path."""
    name = entry.name
    if name.startswith(".") or name == "__pycache__" or name.endswith((".pyc", ".pyo")):
        return
    if entry.is_symlink() or entry.is_junction():
        issues.append(new_issue("L005", f"{rel}/{inner}", f"symbolic links are not allowed: {inner} is a link"))
    elif entry.is_dir():
        for child in sorted(entry.iterdir(), key=lambda p: p.name):
            _walk(child, f"{inner}/{child.name}", rel, found, issues)
    elif entry.is_file():
        if _PATH_CHARS.fullmatch(inner):
            found[inner] = entry.read_bytes()
        else:
            issues.append(new_issue("L005", f"{rel}/{inner}", f"a pack path may use only A-Z a-z 0-9 _ . / - (found {inner!r})"))


# --- SKILL.md -------------------------------------------------------------------------------------------------------------------


def _provided_problem(entry: str, files: Mapping[str, bytes]) -> str | None:
    if not _PROVIDED.fullmatch(entry) or any(part in ("", ".", "..") for part in entry.split("/")):
        return "is not a pack-relative POSIX path"
    if entry not in files:
        return "is not a file of this pack (SKILL.md and the files under tables/, checks/, templates/ and rubrics/ are)"
    return None


def _skill(data: bytes, rel: str, pack: str, files: Mapping[str, bytes], issues: list[ContentIssue]) -> PackSpec | None:
    try:
        lines = normalise_text(data, path=rel, require_nfc=False).split("\n")
        close = front_matter_end(lines, rel)
        document, marks = parse_yaml("\n".join(lines[1:close]), path=rel, first_line=2)
    except ContentError as error:
        issues.extend(error.issues)
        return None
    try:
        spec = PackSpec.model_validate(document)
    except ValidationError as error:
        issues.extend(pydantic_issues(error, path=rel, marks=marks))
        return None
    if spec.name != pack:
        issues.append(issue_at("L005", rel, marks, ("name",), f"the name of a pack is its directory {pack!r}, not {spec.name!r}"))
    for field in ("tables", "checks", "rubrics", "templates"):
        for index, entry in enumerate(getattr(spec.provides, field)):
            problem = _provided_problem(entry, files)
            if problem is not None:
                issues.append(issue_at("L005", rel, marks, ("provides", field, index),
                                       f"`provides.{field}` entry {entry!r} {problem}"))
    if spec.applies_when is not None:
        try:
            outside = validate_roots(parse(spec.applies_when), ROOTS)
        except ConditionSyntaxError as error:
            issues.append(issue_at("L006", rel, marks, ("applies_when",), f"`applies_when` is not a condition: {error}"))
        else:
            if outside:
                issues.append(issue_at("L006", rel, marks, ("applies_when",),
                                       f"`applies_when` reads {', '.join(outside)}, outside the roots {', '.join(ROOTS)}"))
    return spec


# --- checks/checks.yaml, templates ----------------------------------------------------------------------------------------------


def _checks(data: bytes, rel: str, pack: str, files: Mapping[str, bytes], issues: list[ContentIssue]) -> list[CheckInfo]:
    try:
        document, marks = parse_yaml(normalise_text(data, path=rel, require_nfc=False), path=rel, first_line=1)
    except ContentError as error:                       # a root that is not a mapping is a registry problem, so L014
        issues.extend(new_issue("L014", i.path, i.message, i.line, i.column) if i.code == "L004" else i for i in error.issues)
        return []
    found = []
    for key, entry in document.items():                  # type: ignore[union-attr]
        before = len(issues)
        if not re.fullmatch(CHECK_ID, key):
            issues.append(issue_at("L014", rel, marks, (key,),
                                   f"{key!r} is not a check id (area.name, like leak.temporal_split)"))
        if not isinstance(entry, dict):
            issues.append(issue_at("L014", rel, marks, (key,), f"check {key}: the entry must be a mapping"))
            continue
        if "on_fail_default" in entry and entry["on_fail_default"] not in ON_FAIL_DEFAULTS:
            issues.append(issue_at("L014", rel, marks, (key, "on_fail_default"),
                                   f"check {key}: `on_fail_default` must be one of {', '.join(ON_FAIL_DEFAULTS)}, "
                                   f"not {entry['on_fail_default']!r}"))
        if "blocking_default" in entry and not isinstance(entry["blocking_default"], bool):
            issues.append(issue_at("L014", rel, marks, (key, "blocking_default"),
                                   f"check {key}: `blocking_default` must be a boolean, not {entry['blocking_default']!r}"))
        if len(issues) == before:                         # N2: the frozen format only on an entry M3a's checks passed
            checked = _entry(key, entry, rel, marks, files, issues)
            if len(issues) == before:
                found.append(CheckInfo(id=key, pack=pack, on_fail_default=entry.get("on_fail_default"),
                                       blocking_default=entry.get("blocking_default"), entry=checked))
    return found


def _entry(key: str, entry: dict, rel: str, marks: Marks, files: Mapping[str, bytes],
           issues: list[ContentIssue]) -> CheckEntry | None:
    """`entry` as `CheckEntry` (ruling 22: each error L014 where `nearest` puts it), its module file, its `skip_when` (L006)."""
    try:
        checked = CheckEntry.model_validate(entry)
    except ValidationError as error:
        mine = {loc[1:]: mark for loc, mark in marks.items() if loc[:1] == (key,)}
        issues.extend(new_issue("L014", rel, f"check {key}: {i.message}", i.line, i.column)
                      for i in pydantic_issues(error, path=rel, marks=mine))
        return None
    module = checked.entry.partition(":")[0]
    if f"checks/{module}.py" not in files:
        issues.append(issue_at("L014", rel, marks, (key, "entry"),
                               f"check {key}: `entry` {checked.entry} names no file checks/{module}.py of the pack"))
    problem = None if checked.skip_when is None else _skip_problem(key, checked.skip_when)
    if problem is not None:
        issues.append(issue_at("L006", rel, marks, (key, "skip_when"), f"check {key}: {problem}"))
    return checked


def _skip_problem(check_id: str, text: str) -> str | None:
    """Why `text` is no `skip_when` of `check_id` (M5a 6.2, ruling 6), else None."""
    if "$" in text:                                       # parse drops a leading `$`, so it is refused before parsing
        return "`skip_when` is written without `$` (M5a 6.2)"
    try:
        condition = parse(text)
    except ConditionSyntaxError as error:
        return f"`skip_when` is not a condition: {error}"
    outside = validate_roots(condition, SKIP_ROOTS)
    if outside:
        return f"`skip_when` reads {', '.join(outside)}, outside the roots {', '.join(SKIP_ROOTS)}"
    read = [p for p in paths(condition) if p.split(".")[0] != "args" and not p.startswith("artifact.profile.")]
    if is_floor(check_id) and read:                       # an artifact other than the profile may be agent-written
        return f"`skip_when` of a floor check reads {', '.join(read)}; it may read args and artifact.profile.* only"
    return None


def _too_deep(text: str) -> tuple[int, int] | None:
    """The (line, column) of the bracket that opens depth 33 in JSON `text`, else None. Brackets inside strings do not count."""
    depth, in_string, escaped = 0, False, False
    for index, char in enumerate(text):
        if in_string:
            in_string, escaped = not (char == '"' and not escaped), char == "\\" and not escaped
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return text.count("\n", 0, index) + 1, index - (text.rfind("\n", 0, index) + 1) + 1
        elif char in "]}":
            depth -= 1
    return None


def _schema_id(data: bytes, rel: str, issues: list[ContentIssue]) -> tuple[str, str] | None:
    """The template's schema id and its normalised text; None, with the issues, when it has no valid id."""
    try:
        text = normalise_text(data, path=rel, require_nfc=False)
    except ContentError as error:
        issues.extend(error.issues)
        return None
    deep = _too_deep(text)                                  # before parsing: json.loads recurses (M3a-D49)
    if deep is not None:
        issues.append(new_issue("L005", rel, f"the schema template is nested more than {MAX_DEPTH} deep", *deep))
        return None
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        issues.append(new_issue("L005", rel, f"the schema template is not valid JSON: {error.msg}", error.lineno, error.colno))
        return None
    except ValueError as error:                              # an int of more than 4300 digits, for one
        issues.append(new_issue("L005", rel, f"the schema template is not valid JSON: {error}"))
        return None
    if not isinstance(document, dict):
        issues.append(new_issue("L005", rel, "a schema template must be a JSON object"))
        return None
    value = document.get("$id")
    if isinstance(value, str) and value.startswith(SCHEMA_PREFIX) and re.fullmatch(SCHEMA_ID, value[len(SCHEMA_PREFIX):]):
        return value[len(SCHEMA_PREFIX):], text
    issues.append(new_issue("L005", rel, f"the `$id` of a schema template is art-contract:<schema id>, not {value!r}"))
    return None


# --- the pack -------------------------------------------------------------------------------------------------------------------


def load_pack(path: Path, *, root: Path) -> LoadedPack:
    """Read one pack directory. Raises `ContentError` (L001 to L006, L010, L011, L014); a missing directory or an unreadable file
    raises `OSError`."""
    return _load_pack_with_tables(path, root=root)[0]


def _load_pack_with_tables(path: Path, *, root: Path) -> tuple[LoadedPack, dict[str, DecisionTable]]:
    """`load_pack` and the pack's tables by key, parsed from the same bytes that the pack digest hashed (read once)."""
    rel = relative_path(path, root)
    pack = rel.removeprefix("skills/")
    if not rel.startswith("skills/") or not re.fullmatch(PACK_NAME, pack):
        message = "a skill pack lives at skills/<area>.<name>, like skills/stats.test_selection"
        raise ContentError([new_issue("L005", rel, message)])
    refuse_links(root, rel)
    issues: list[ContentIssue] = []
    entries = {entry.name: entry for entry in path.iterdir()}
    files: dict[str, bytes] = {}
    for name in ("SKILL.md", *_PACK_DIRS):
        if name in entries:
            _walk(entries[name], name, rel, files, issues)
    sums: dict[str, str] = {}
    for name, data in files.items():
        try:
            sums[name] = content_sha256(data, path=f"{rel}/{name}")
        except ContentError as error:
            issues.extend(error.issues)
    spec = None
    skill = entries.get("SKILL.md")
    if skill is None:
        issues.append(new_issue("L005", rel, "a skill pack has a SKILL.md"))
    elif "SKILL.md" in files:
        spec = _skill(files["SKILL.md"], f"{rel}/SKILL.md", pack, files, issues)
    elif not (skill.is_symlink() or skill.is_junction()):                  # a link is reported by _walk already
        issues.append(new_issue("L005", f"{rel}/SKILL.md", "SKILL.md must be a regular file"))
    has_checks = "checks/checks.yaml" in files
    checks = _checks(files["checks/checks.yaml"], f"{rel}/checks/checks.yaml", pack, files, issues) if has_checks else []
    keys = sorted(name[len("tables/"):] for name in files if re.fullmatch(r"tables/[^/]+\.csv", name))
    tables: dict[str, DecisionTable] = {}
    for key in keys:
        table_path = f"{rel}/tables/{key}"
        try:
            if re.fullmatch(TABLE_PATH, table_path) is None:
                message = f"a decision table of pack {pack} lives at skills/{pack}/tables/<file>.csv"
                raise ContentError([new_issue("L005", table_path, message)])
            text = normalise_text(files[f"tables/{key}"], path=table_path, require_nfc=True)
            tables[key] = parse_table(text, pack=pack, path=table_path, digest=sha256_hex(text.encode("utf-8")))
        except ContentError as error:
            issues.extend(error.issues)
    templates = [name for name in sorted(files) if re.fullmatch(r"templates/[^/]+\.schema\.json", name)]
    found = [kept for name in templates if (kept := _schema_id(files[name], f"{rel}/{name}", issues)) is not None]
    ids = [schema_id for schema_id, _ in found]
    schema_ids = sorted(set(ids))
    if issues:
        raise ContentError(issues)
    loaded = LoadedPack(
        spec=spec, digest=digest({"files": [[name, sums[name]] for name in sorted(sums)]}), path=rel,    # type: ignore[arg-type]
        checks=tuple(sorted(checks, key=lambda check: check.id)), tables=tuple(keys),
        rubrics=tuple(sorted(f"{rel}/{name}" for name in files if re.fullmatch(r"rubrics/[^/]+\.md", name))),
        schema_ids=tuple(schema_ids),
        templates={schema_id: text for schema_id, text in found if ids.count(schema_id) == 1},
    )
    return loaded, tables
